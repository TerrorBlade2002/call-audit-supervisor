"""Shared Gemini (google-genai SDK) plumbing for the judge + narrative.

The client talks to either the **Developer API** (Google AI Studio, API key) or **Vertex AI**
(Google Cloud, service account), chosen by ``GEMINI_BACKEND``. SDK errors are translated to
our retry/backoff error classes so the existing retry policy applies unchanged.

Request order is fixed for implicit caching: everything that is the same for every call of a
process comes first (system instruction, then the knowledge-base documents, then the
scorecard/checklist text), and the call's own content last (recording, transcript). Gemini
reuses a cached copy of an identical prefix at a 90-95% discount once it is long enough.

Audio is handed to the agents as an ``AudioRef`` — either a **Files API reference**
(uploaded once per job, referenced by every agent that needs it) or **inline bytes**
(the fallback). The Files API path avoids the Developer API's ~20 MB inline request
ceiling and stops re-sending the same audio in every agent call of a job.
"""

from __future__ import annotations

import asyncio
import io
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Protocol

from google import genai
from google.genai import errors as genai_errors
from google.genai import types
from pydantic import BaseModel

from app.config import RateLimitSettings, Settings
from app.ratelimit.backoff import (
    FatalError,
    RateLimitError,
    RetryableError,
    retry_async,
)

_AUDIO_MIME = {
    ".mp3": "audio/mp3",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".aac": "audio/aac",
    ".opus": "audio/opus",
    ".webm": "audio/webm",
    ".mpeg": "audio/mpeg",
    ".mpga": "audio/mpeg",
}


@dataclass(frozen=True)
class AudioRef:
    """Recording audio passed to the multimodal judge.

    Either a Files API reference (``file_uri`` set; preferred — uploaded once per job)
    or inline bytes (``data`` set; the fallback). ``file_name`` is the Files API
    resource name (``files/...``) used for post-job cleanup.
    """

    data: bytes | None
    mime_type: str
    file_uri: str | None = None
    file_name: str | None = None


def audio_part(audio: AudioRef) -> types.Part:
    """The request Part for an AudioRef — URI reference when available, else inline bytes.

    Single builder shared by every multimodal agent so the inline/Files-API decision
    lives in one place (the handler that constructs the AudioRef), not in each agent.
    """
    if audio.file_uri:
        return types.Part.from_uri(file_uri=audio.file_uri, mime_type=audio.mime_type)
    if audio.data is None:  # defensive: an AudioRef must carry one of the two
        raise FatalError("AudioRef has neither file_uri nor inline data")
    return types.Part.from_bytes(data=audio.data, mime_type=audio.mime_type)


def audio_mime_for(key: str) -> str:
    return _AUDIO_MIME.get(PurePosixPath(key).suffix.lower(), "audio/mpeg")


@dataclass(frozen=True)
class KbFile:
    """One knowledge-base document attached to a request, as the original file.

    Like ``AudioRef``: a Files API reference when the upload worked (``file_uri``), else the
    bytes inline (``data``). ``name`` is what the prompt calls the document.
    """

    name: str
    mime_type: str
    file_uri: str | None = None
    data: bytes | None = None

    def part(self) -> types.Part:
        if self.file_uri:
            return types.Part.from_uri(file_uri=self.file_uri, mime_type=self.mime_type)
        if self.data is None:
            raise FatalError(f"knowledge-base document {self.name!r} has no content")
        return types.Part.from_bytes(data=self.data, mime_type=self.mime_type)


@dataclass(frozen=True)
class KnowledgeBase:
    """The client's knowledge-base documents, attached to the request as their original files
    (PDF, Word, Excel, PowerPoint, text) so the model reads tables, layout and images too —
    nothing is lost to a text extractor. Resolved once per job and shared by every agent."""

    files: tuple[KbFile, ...]

    @property
    def names(self) -> list[str]:
        return [f.name for f in self.files]

    def parts(self) -> list[types.Part]:
        """A label before each document, then the document itself, so the model can tell the
        documents apart and cite them by name."""
        out: list[types.Part] = []
        for i, f in enumerate(self.files, start=1):
            out.append(types.Part.from_text(text=f"KNOWLEDGE BASE DOCUMENT {i}: {f.name}"))
            out.append(f.part())
        return out


def kb_parts(kb: KnowledgeBase | None) -> list[types.Part]:
    return kb.parts() if kb and kb.files else []


def ordered_parts(
    *,
    kb: KnowledgeBase | None,
    static_text: str,
    audio: AudioRef | None,
    call_text: str,
) -> list[types.Part]:
    """A request's parts, static first so consecutive calls share a cacheable prefix:
    knowledge-base documents, then the text that is the same for every call of the process
    (scorecard, checklist, instructions), then this call's recording and transcript."""
    parts = kb_parts(kb)
    if static_text:
        parts.append(types.Part.from_text(text=static_text))
    if audio is not None:
        parts.append(audio_part(audio))
    parts.append(types.Part.from_text(text=call_text))
    return parts


def kb_note(kb: KnowledgeBase | None) -> str:
    """The prompt line pointing at the attached documents ('' when there are none)."""
    if not kb or not kb.files:
        return ""
    listed = "; ".join(f"{i}. {n}" for i, n in enumerate(kb.names, start=1))
    return (
        "KNOWLEDGE BASE: the client's operational documents are attached above "
        f"({listed}). Read them thoroughly and use them as the reference for this process.\n\n"
    )


#: Used in place of the transcript block when the portfolio does not transcribe calls.
NO_TRANSCRIPT_NOTE = (
    "TRANSCRIPT: none. This call was not transcribed. Listen to the attached recording and "
    "judge everything from what you hear. Quote evidence as you heard it, and give the time "
    "in seconds into the recording where it was said.\n\n"
)

_UNREADABLE_MEDIA_MARKERS = (
    "corrupted, or malformed",
    "the document has no pages",
    "unsupported mime type",
    "unable to process input",
)
_TOO_LARGE_MARKERS = ("exceeds the maximum number of tokens", "input token count")


def explain_media_error(
    exc: BaseException, *, kb: KnowledgeBase | None, has_audio: bool
) -> str | None:
    """A plain-words message for a request the model refused because of an attachment, or
    None when the error is about something else. Used by the job handlers so a bad file
    shows up on the call as an actionable sentence instead of a raw API error."""
    text = str(exc).lower()
    docs = "; ".join(kb.names) if kb and kb.files else ""
    if any(m in text for m in _TOO_LARGE_MARKERS) and docs:
        return (
            "The knowledge base for this process is too large for the AI to read together "
            f"with the call ({docs}). Remove or split documents in the Knowledge Base, then "
            "process the call again."
        )
    if any(m in text for m in _UNREADABLE_MEDIA_MARKERS):
        if docs:
            what = "the recording or one of these knowledge-base documents" if has_audio else (
                "one of these knowledge-base documents"
            )
            return (
                f"The AI couldn't read {what}: {docs}. Re-upload the document (or the "
                "recording), then process the call again."
            )
        if has_audio:
            return (
                "The AI couldn't read the recording; it may be damaged or in an unsupported "
                "format. Re-upload it, then process the call again."
            )
    return None


class AudioUploader(Protocol):
    """Uploads a file (recording audio or a knowledge-base document) to a provider file
    store; returns a referenceable AudioRef (``mime_type`` + ``file_uri``)."""

    async def upload(self, data: bytes, mime_type: str) -> AudioRef:
        ...

    async def delete(self, file_name: str) -> None:
        ...


class GeminiFileUploader:
    """Gemini Files API uploader (Developer API; free 20 GB store, 48 h auto-expiry).

    ``upload`` pushes the bytes once and polls until the file is ACTIVE, so the returned
    reference is immediately usable by ``generate_content``. Transient failures retry on
    the standard ladder; the *caller* decides the fallback (inline bytes) on final failure.
    ``delete`` is best-effort post-job hygiene — files self-expire after 48 h regardless.
    """

    def __init__(
        self,
        *,
        client: Any,
        retry: RateLimitSettings,
        poll_seconds: float = 2.0,
        timeout_seconds: float = 120.0,
        sleep_fn: Any = asyncio.sleep,
    ) -> None:
        self._client = client
        self._retry = retry
        self._poll = poll_seconds
        self._timeout = timeout_seconds
        self._sleep = sleep_fn

    @staticmethod
    def _state_name(file: Any) -> str:
        state = getattr(file, "state", None)
        return getattr(state, "name", str(state) if state is not None else "")

    async def _wait_active(self, name: str, first: Any) -> Any:
        """Poll files.get until ACTIVE (audio is usually ACTIVE immediately)."""
        file, waited = first, 0.0
        while self._state_name(file) == "PROCESSING":
            if waited >= self._timeout:
                raise RetryableError(
                    f"Files API file {name} still PROCESSING after {self._timeout:.0f}s"
                )
            await self._sleep(self._poll)
            waited += self._poll
            file = await self._client.aio.files.get(name=name)
        if self._state_name(file) != "ACTIVE":
            raise RetryableError(f"Files API file {name} in state {self._state_name(file)}")
        return file

    async def upload(self, data: bytes, mime_type: str) -> AudioRef:
        async def _do() -> AudioRef:
            try:
                file = await self._client.aio.files.upload(
                    file=io.BytesIO(data),
                    config=types.UploadFileConfig(mime_type=mime_type),
                )
                file = await self._wait_active(str(file.name), file)
            except (RetryableError, RateLimitError, FatalError):
                raise
            except Exception as exc:  # noqa: BLE001 — translated to retry taxonomy
                raise translate_genai_error(exc) from exc
            return AudioRef(
                data=None,
                mime_type=mime_type,
                file_uri=str(file.uri),
                file_name=str(file.name),
            )

        return await retry_async(
            _do,
            max_attempts=self._retry.retry_max_attempts,
            base=self._retry.retry_base_seconds,
            cap=self._retry.retry_cap_seconds,
            jitter_ratio=self._retry.retry_jitter_ratio,
        )

    async def delete(self, file_name: str) -> None:
        try:
            await self._client.aio.files.delete(name=file_name)
        except Exception:  # noqa: BLE001 — best-effort; files auto-expire in 48 h
            pass


def _vertex_credentials(settings: Settings) -> Any:
    """Service-account credentials from GOOGLE_SERVICE_ACCOUNT_JSON (JSON or base64 of it);
    None means Application Default Credentials."""
    raw = settings.google_service_account_json.strip()
    if not raw:
        return None
    import base64
    import json

    from google.oauth2 import service_account

    text = raw if raw.startswith("{") else base64.b64decode(raw).decode("utf-8")
    return service_account.Credentials.from_service_account_info(  # type: ignore[no-untyped-call]
        json.loads(text), scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )


def build_gemini_client(
    settings: Settings, backend: str | None = None, location: str | None = None
) -> genai.Client:
    """A Gemini client for one service: ``backend`` "developer" or "vertex" (default: the
    configured GEMINI_BACKEND) and, for Vertex AI, its ``location``. Build once and reuse:
    app.judge.provider keeps one per service."""
    backend = backend or ("vertex" if settings.uses_vertex else "developer")
    if backend == "vertex":
        return genai.Client(
            vertexai=True,
            project=settings.vertex_project,
            location=location or settings.google_cloud_location or "global",
            credentials=_vertex_credentials(settings),
        )
    return genai.Client(api_key=settings.gemini_api_key, vertexai=False)


def is_vertex_client(client: Any) -> bool:
    """Whether a Gemini client talks to Vertex AI (False for the Gemini API and test fakes)."""
    return bool(getattr(getattr(client, "_api_client", None), "vertexai", False))


def cache_policy(client: Any) -> dict[str, Any]:
    """Extra ``GenerateContentConfig`` fields: requests do not write to Google's cache.

    From 12 Jan 2027 every cache write costs 1.25x the input price on Gemini 4 models, and
    an implicit write stores the whole request (all but its last ~2,000 tokens). A later
    request reads it back at 5% only if it starts with that whole request. Measured on
    2026-12-21 with real QA audits: on Vertex AI a call re-audited unchanged a few minutes
    later read 95% of its request from the cache, but a different call of the same process
    read nothing, because its recording differs straight after the shared start (knowledge
    base, instructions, checklist). The Gemini API returned no cached tokens at all. So
    writing would add about a quarter to the input cost of every call to save on almost
    none; writes are off on both services. ``client`` is kept for a per-service rule."""
    del client
    return {"http_options": types.HttpOptions(extra_body={"cacheControl": {"mode": "OFF"}})}


def strip_developer_unsupported_schema_keywords(schema: Any) -> Any:
    """Return a copy of a JSON schema without Gemini Developer API-incompatible keywords."""
    if isinstance(schema, dict):
        return {
            key: strip_developer_unsupported_schema_keywords(value)
            for key, value in schema.items()
            if key not in {"additionalProperties", "additional_properties"}
        }
    if isinstance(schema, list):
        return [strip_developer_unsupported_schema_keywords(value) for value in schema]
    return schema


def response_schema_kwargs(
    default_schema: type[BaseModel],
    schema_override: dict[str, Any] | None,
) -> dict[str, Any]:
    if schema_override is not None:
        return {
            "response_json_schema": strip_developer_unsupported_schema_keywords(schema_override)
        }
    return {"response_schema": default_schema}


def translate_genai_error(exc: Exception) -> Exception:
    """Map google-genai SDK errors to our retryable/fatal taxonomy."""
    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None)
        if code == 429:
            return RateLimitError(str(exc))
        if isinstance(code, int) and 500 <= code < 600:
            return RetryableError(str(exc))
        return FatalError(str(exc))
    return exc
