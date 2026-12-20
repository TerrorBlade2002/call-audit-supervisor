"""Knowledge-base documents (FR5): upload, list, rename, delete. Retained (no 30-day lifecycle).

Documents are attached to the AI's requests as the ORIGINAL files (PDF, Word, Excel,
PowerPoint, text) — nothing is converted to text first, so tables, layout and scanned pages
reach the model intact. That makes the upload the place to catch a file the AI cannot read:
each file is opened and checked (type, size, damage, password), then shown once to the
portfolio's AI model, and refused with a plain-words reason if it cannot be read. Each file
of an upload succeeds or fails on its own.
"""

from __future__ import annotations

import uuid
from pathlib import PurePosixPath
from typing import Annotated, Any

import structlog
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import record_audit
from app.authz import AuthContext, authorize
from app.config import settings
from app.costs.usage import collect_usage, store_usage
from app.db import get_session
from app.judge.gemini import build_gemini_client
from app.kb.ai_check import CheckUnavailable, ai_read_check
from app.kb.attach import SEED_PREFIX
from app.kb.extract import sha256_hex
from app.kb.formats import kind_for
from app.kb.validate import check_document
from app.models import Document
from app.processing import get_processing_settings, public_text
from app.rbac import Action
from app.schemas import DocumentOut, KbRejectedOut, KbUploadOut, RenameRequest
from app.storage import build_storage, kb_key

router = APIRouter(tags=["kb"])
log = structlog.get_logger("kb")

_gemini_client: Any = None


def get_gemini_client() -> Any:
    """The Gemini client for the upload read-check (None when no key is configured)."""
    global _gemini_client
    if _gemini_client is None and settings.gemini_configured:
        _gemini_client = build_gemini_client(settings)
    return _gemini_client


def document_out(doc: Document) -> DocumentOut:
    """A document as the UI shows it, including whether the AI can read its type."""
    seed = doc.r2_uri.startswith(SEED_PREFIX)
    kind = "Text" if seed else (kind_for(doc.r2_uri) or kind_for(doc.filename))
    return DocumentOut(
        id=doc.id,
        filename=doc.filename or (
            PurePosixPath(doc.r2_uri.removeprefix(SEED_PREFIX)).name if seed else None
        ),
        page_count=doc.page_count,
        sha256=doc.sha256,
        created_at=doc.created_at,
        kind=kind,
        ai_readable=kind is not None,
    )


@router.post("/portfolios/{pid}/kb/upload", response_model=KbUploadOut, status_code=201)
async def upload_kb(
    pid: uuid.UUID,
    ctx: Annotated[AuthContext, Depends(authorize(Action.KB_MANAGE))],
    session: Annotated[AsyncSession, Depends(get_session)],
    files: Annotated[list[UploadFile], File()],
) -> KbUploadOut:
    """Server-side KB upload: check each file, then store and register the readable ones."""
    storage = build_storage(settings)
    model = (await get_processing_settings(session, pid)).ai_model
    client = get_gemini_client() if settings.kb_ai_read_check else None
    with collect_usage() as usage:
        added: list[Document] = []
        rejected: list[KbRejectedOut] = []
        warnings: list[str] = []
        for f in files:
            filename = PurePosixPath(f.filename or "document").name
            data = await f.read()
            check = check_document(filename, data)
            if not check.ok or check.mime_type is None:
                rejected.append(
                    KbRejectedOut(filename=filename, reason=check.problem or "Unreadable.")
                )
                continue
            if client is not None:
                try:
                    problem = await ai_read_check(
                        client=client, model=model, data=data, mime_type=check.mime_type
                    )
                except CheckUnavailable as exc:
                    log.warning("kb.ai_check_unavailable", filename=filename, error=str(exc))
                    warnings.append(
                        f"{filename}: added, but the AI read-check couldn't run right now "
                        f"({public_text(str(exc))}). The document will still be attached "
                        "to calls."
                    )
                else:
                    if problem is not None:
                        rejected.append(
                            KbRejectedOut(filename=filename, reason=public_text(problem) or problem)
                        )
                        continue
            key = kb_key(pid, filename)
            await storage.put_kb(key, data, check.mime_type)
            doc = Document(
                portfolio_id=pid, r2_uri=key, filename=filename,
                page_count=check.page_count, sha256=sha256_hex(data),
            )
            session.add(doc)
            added.append(doc)
        await session.flush()
        if added:
            await record_audit(
                session, actor_id=ctx.user.id, action="kb.upload",
                entity="portfolio", entity_id=pid, meta={"count": len(added)},
            )
    await store_usage(session, usage, portfolio_id=pid)
    await session.commit()
    return KbUploadOut(
        added=[document_out(d) for d in added], rejected=rejected, warnings=warnings
    )


@router.patch("/portfolios/{pid}/kb/{doc_id}/rename", response_model=DocumentOut)
async def rename_kb(
    pid: uuid.UUID,
    doc_id: uuid.UUID,
    body: RenameRequest,
    ctx: Annotated[AuthContext, Depends(authorize(Action.KB_MANAGE))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DocumentOut:
    """Rename a KB document's display name (local to this portfolio's copy — independent of any
    copies shared to other portfolios; the stored file is unchanged). The name is also what
    the AI is told the document is called. The file's type comes from the stored file, so a
    rename cannot change how the document is attached."""
    doc = await session.scalar(
        select(Document).where(Document.id == doc_id, Document.portfolio_id == pid)
    )
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="document not found")
    doc.filename = body.name.strip()
    await record_audit(
        session, actor_id=ctx.user.id, action="kb.rename",
        entity="document", entity_id=doc_id, meta={"filename": body.name.strip()},
    )
    await session.commit()
    await session.refresh(doc)
    return document_out(doc)


@router.delete("/portfolios/{pid}/kb/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_kb(
    pid: uuid.UUID,
    doc_id: uuid.UUID,
    ctx: Annotated[AuthContext, Depends(authorize(Action.KB_MANAGE))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    doc = await session.scalar(
        select(Document).where(Document.id == doc_id, Document.portfolio_id == pid)
    )
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="document not found")
    if not doc.r2_uri.startswith(SEED_PREFIX):
        try:
            await build_storage(settings).delete_kb(doc.r2_uri)
        except Exception as exc:  # noqa: BLE001 — best-effort object delete
            log.warning("kb.delete_object_failed", key=doc.r2_uri, error=str(exc)[:80])
    await session.delete(doc)
    await record_audit(
        session, actor_id=ctx.user.id, action="kb.delete",
        entity="document", entity_id=doc_id, meta={"filename": doc.filename},
    )
    await session.commit()


@router.get("/portfolios/{pid}/kb", response_model=list[DocumentOut])
async def list_kb(
    pid: uuid.UUID,
    _ctx: Annotated[AuthContext, Depends(authorize(Action.KB_VIEW))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[DocumentOut]:
    rows = await session.scalars(
        select(Document).where(Document.portfolio_id == pid).order_by(Document.created_at)
    )
    return [document_out(d) for d in rows]
