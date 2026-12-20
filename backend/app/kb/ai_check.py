"""Upload-time check that the AI can actually read a knowledge-base document.

The file checks in ``app.kb.validate`` catch damaged and password-protected files, but only
the model can say whether it can read what is inside (a PDF can open fine and still be
blank pages). So after those checks the document is shown to the portfolio's own model once,
the way it will be attached to every call, and the model says whether it can read it.

Three outcomes: readable (None), not readable (a reason in plain words), or the check could
not run (``CheckUnavailable``: network, rate limit, timeout). The upload refuses a document
only on a definite "not readable"; a check that could not run saves the document with a
warning, so an AI outage never blocks an admin from managing the knowledge base.
"""

from __future__ import annotations

import asyncio
import io
from typing import Any

from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel, Field

from app.costs.usage import record_gemini

CHECK_TIMEOUT_SECONDS = 150.0

_PROMPT = (
    "This document was uploaded to a contact-centre knowledge base: scripts, procedures, "
    "rebuttals, rate sheets and similar. Check whether you can read its content, including "
    "text inside tables, slides and scanned pages. Set readable=true if you can read it. Set "
    "readable=false only if it is blank, unreadable, corrupted, or has no usable content, and "
    "say why in one short sentence a non-technical person understands."
)


class ReadCheck(BaseModel):
    readable: bool
    problem: str = Field(default="", description="Why it cannot be read; empty if readable.")


class CheckUnavailable(Exception):
    """The check could not run; the document is not judged either way."""


async def ai_read_check(
    *,
    client: Any,
    model: str,
    data: bytes,
    mime_type: str,
    limit_seconds: float = CHECK_TIMEOUT_SECONDS,
) -> str | None:
    """None when the model can read the document, else the reason it cannot."""
    try:
        return await asyncio.wait_for(_check(client, model, data, mime_type), limit_seconds)
    except TimeoutError as exc:
        raise CheckUnavailable("the AI took too long to respond") from exc


def _is_vertex(client: Any) -> bool:
    return bool(getattr(getattr(client, "_api_client", None), "vertexai", False))


async def _check(client: Any, model: str, data: bytes, mime_type: str) -> str | None:
    uploaded = None
    try:
        if _is_vertex(client):
            # Vertex AI has no Files API: the document goes inline, as it does on every call.
            doc_part = types.Part.from_bytes(data=data, mime_type=mime_type)
        else:
            uploaded = await client.aio.files.upload(
                file=io.BytesIO(data), config=types.UploadFileConfig(mime_type=mime_type)
            )
            while getattr(getattr(uploaded, "state", None), "name", "") == "PROCESSING":
                await asyncio.sleep(2)
                uploaded = await client.aio.files.get(name=uploaded.name)
            state = getattr(getattr(uploaded, "state", None), "name", "")
            if state == "FAILED":
                return (
                    "The AI couldn't process this file; it may be damaged. Re-export it and "
                    "try again."
                )
            doc_part = types.Part.from_uri(file_uri=uploaded.uri, mime_type=mime_type)
        resp = await client.aio.models.generate_content(
            model=model,
            contents=[
                types.Content(
                    role="user",
                    parts=[doc_part, types.Part.from_text(text=_PROMPT)],
                )
            ],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=ReadCheck,
                temperature=0.0,
            ),
        )
        record_gemini(resp, step="kb_check", model=model)
        verdict = ReadCheck.model_validate_json(resp.text or "")
        if verdict.readable:
            return None
        problem = verdict.problem.strip() or "The AI couldn't read any content in it."
        return f"The AI couldn't read this document: {problem}"
    except genai_errors.ClientError as exc:
        if getattr(exc, "code", None) == 400:
            return (
                "The AI couldn't open this file; it may be damaged or saved in a way it can't "
                "read. Open it, save it again (or export it as PDF), and upload it again."
            )
        raise CheckUnavailable(str(exc)[:160]) from exc
    except (CheckUnavailable, TimeoutError, asyncio.CancelledError):
        raise
    except Exception as exc:  # noqa: BLE001 — network / 5xx / bad JSON: not a verdict
        raise CheckUnavailable(str(exc)[:160]) from exc
    finally:
        if uploaded is not None:
            try:
                await client.aio.files.delete(name=uploaded.name)
            except Exception:  # noqa: BLE001 — best-effort; files expire on their own
                pass
