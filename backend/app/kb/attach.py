"""Attach a portfolio's knowledge-base documents to the AI requests, as the original files.

Once per job, the selected documents (or all of the portfolio's documents) become a
``KnowledgeBase`` that every agent of that job attaches. Each document is uploaded to
Gemini's file store and the reference is REUSED across jobs for a day: the file store keeps
files for 48 hours, so a busy process uploads each document about once a day instead of once
per call. The reuse key is the document's content hash, so a replaced document is uploaded
afresh. If the file store is unavailable the bytes are sent inline instead (the same fallback
as the recording).

A document that cannot be attached (its stored file is missing, or its type is one the AI
cannot read — only possible for documents added before upload checks existed) is left out and
logged; the Knowledge Base panel marks such documents so an admin can replace them.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePosixPath

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.judge.gemini import AudioUploader, KbFile, KnowledgeBase
from app.kb.formats import TXT, mime_for
from app.models import Document
from app.ratelimit.backoff import RetryableError
from app.storage import StorageService

log = structlog.get_logger("kb.attach")

SEED_PREFIX = "seed://"
#: Re-upload after this long. The file store deletes files after 48 h; a day leaves a wide
#: margin for a job that starts just before a reference would have expired.
REUSE_SECONDS = 24 * 3600


@dataclass(frozen=True)
class KbDoc:
    id: uuid.UUID
    name: str
    r2_uri: str
    sha256: str
    text: str | None


async def load_kb_docs(
    session: AsyncSession, portfolio_id: uuid.UUID, doc_ids: list[uuid.UUID] | None = None
) -> list[KbDoc]:
    """The documents a call uses: the selected ones, or all of the portfolio's (None/empty)."""
    q = select(Document).where(Document.portfolio_id == portfolio_id)
    if doc_ids:
        q = q.where(Document.id.in_(doc_ids))
    # Always the same order: documents uploaded together share a created_at, and a request
    # that lists them in a different order no longer starts like the last one, so nothing
    # can be read back from the cache.
    rows = (await session.scalars(q.order_by(Document.created_at, Document.id))).all()
    return [
        KbDoc(
            id=d.id,
            name=d.filename or PurePosixPath(d.r2_uri.removeprefix(SEED_PREFIX)).name,
            r2_uri=d.r2_uri,
            sha256=d.sha256,
            text=d.text,
        )
        for d in rows
    ]


class KbAttacher:
    """Builds the per-job KnowledgeBase, reusing uploaded files across jobs (see module doc)."""

    def __init__(
        self,
        *,
        storage: StorageService,
        uploader: AudioUploader | None,
        reuse_seconds: float = REUSE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._storage = storage
        self._uploader = uploader
        self._reuse = reuse_seconds
        self._clock = clock
        self._cache: dict[tuple[str, str], tuple[str, float]] = {}  # -> (file_uri, uploaded)
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}

    async def resolve(
        self,
        session: AsyncSession,
        portfolio_id: uuid.UUID,
        doc_ids: list[uuid.UUID] | None = None,
    ) -> KnowledgeBase | None:
        docs = await load_kb_docs(session, portfolio_id, doc_ids)
        files = [f for f in [await self._attach(d) for d in docs] if f is not None]
        # One line per job saying exactly what the AI was given, so "did this call use the
        # knowledge base?" can be answered from the worker logs.
        log.info(
            "kb.attached",
            portfolio_id=str(portfolio_id),
            documents=len(docs),
            attached=[f"{f.name} ({f.mime_type})" for f in files],
            left_out=len(docs) - len(files),
        )
        return KnowledgeBase(tuple(files)) if files else None

    async def _attach(self, doc: KbDoc) -> KbFile | None:
        if doc.r2_uri.startswith(SEED_PREFIX):
            # Built-in starter documents ship as text only (no stored file).
            if not doc.text:
                log.warning("kb.document_empty", doc_id=str(doc.id), name=doc.name)
                return None
            mime = TXT
        else:
            # The stored key keeps the uploaded file's extension; the display name can be renamed.
            found = mime_for(doc.r2_uri) or mime_for(doc.name)
            if found is None:
                log.warning("kb.document_unreadable_type", doc_id=str(doc.id), name=doc.name)
                return None
            mime = found

        key = (doc.sha256, mime)
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:  # two jobs needing the same document upload it once
            cached = self._cache.get(key)
            if cached is not None and self._clock() - cached[1] < self._reuse:
                return KbFile(name=doc.name, mime_type=mime, file_uri=cached[0])

            try:
                data = (
                    doc.text.encode("utf-8")
                    if doc.r2_uri.startswith(SEED_PREFIX) and doc.text
                    else await self._storage.get_kb_bytes(doc.r2_uri)
                )
            except Exception as exc:  # noqa: BLE001 — storage trouble: retry, never skip silently
                raise RetryableError(
                    f"Couldn't read the knowledge-base document '{doc.name}' from storage "
                    f"({type(exc).__name__}). The call will be retried."
                ) from exc
            if not data:
                log.warning("kb.document_missing", doc_id=str(doc.id), name=doc.name)
                return None
            if self._uploader is not None:
                try:
                    ref = await self._uploader.upload(data, mime)
                except Exception as exc:  # noqa: BLE001 — inline keeps the job moving
                    log.warning(
                        "kb.files_api_fallback_inline",
                        doc_id=str(doc.id), bytes=len(data), error=str(exc)[:200],
                    )
                else:
                    if ref.file_uri:
                        self._cache[key] = (ref.file_uri, self._clock())
                        return KbFile(name=doc.name, mime_type=mime, file_uri=ref.file_uri)
            return KbFile(name=doc.name, mime_type=mime, data=data)
