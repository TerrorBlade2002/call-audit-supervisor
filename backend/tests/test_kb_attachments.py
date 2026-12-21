"""Knowledge base as attached files: the upload checks, the per-job attacher, plain errors.

The original documents are attached to the AI's requests (nothing is extracted to text), so a
file the AI cannot read has to be caught when it is uploaded, with a reason the admin can act
on. Each file of an upload stands or falls on its own.
"""

from __future__ import annotations

import io
import uuid
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from httpx import AsyncClient
from pypdf import PdfWriter
from sqlalchemy import select

import app.kb.validate as validate_mod
from app.api import kb as kb_api
from app.config import settings
from app.db import session_scope
from app.judge.gemini import AudioRef, KbFile, KnowledgeBase, explain_media_error, kb_note
from app.kb.ai_check import CheckUnavailable
from app.kb.attach import KbAttacher
from app.kb.extract import sha256_hex
from app.kb.validate import check_document
from app.models import Document, Portfolio
from app.storage import FakeStorage, build_storage


def _pdf(pages: int = 1, password: str | None = None) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    if password:
        writer.encrypt(password)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _ooxml(main_part: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as package:
        package.writestr("[Content_Types].xml", "<Types/>")
        package.writestr(main_part, "<doc/>")
    return buf.getvalue()


DOCX = _ooxml("word/document.xml")
XLSX = _ooxml("xl/workbook.xml")
PPTX = _ooxml("ppt/presentation.xml")


# --- file checks (no network, no storage) ---------------------------------------------------
@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("rates.pdf", _pdf(2)),
        ("script.docx", DOCX),
        ("sheet.xlsx", XLSX),
        ("deck.pptx", PPTX),
        ("notes.txt", b"Rebuttal: offer a plan."),
        ("notes.md", b"# Process"),
        ("codes.csv", b"code,meaning\nPTP,promise to pay\n"),
    ],
)
def test_every_supported_type_passes(name: str, data: bytes) -> None:
    check = check_document(name, data)
    assert check.ok, check.problem
    assert check.mime_type


def test_pdf_page_count_is_kept() -> None:
    assert check_document("rates.pdf", _pdf(3)).page_count == 3


@pytest.mark.parametrize(
    ("name", "data", "expected"),
    [
        ("old.doc", b"\xd0\xcf\x11\xe0", ".doc files can't be read by the AI"),
        ("README", b"text", "(no extension) files can't be read"),
        ("empty.pdf", b"", "The file is empty."),
        ("broken.pdf", b"%PDF-1.4 not really a pdf", "couldn't be opened; it may be damaged"),
        ("locked.pdf", _pdf(1, password="secret"), "password-protected"),
        ("locked.docx", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1rest", "password-protected"),
        ("renamed.docx", XLSX, "isn't a valid Word file"),
        ("junk.xlsx", b"not a zip", "isn't a valid Excel file"),
        ("latin1.txt", "caf\xe9".encode("latin-1"), "isn't UTF-8"),
        ("blank.txt", b"  \n ", "has no text"),
        ("~$C notes.docx", b"\x06owner", "temporary lock file"),
    ],
)
def test_unreadable_files_get_a_reason(name: str, data: bytes, expected: str) -> None:
    check = check_document(name, data)
    assert not check.ok
    assert expected in (check.problem or "")


def test_a_file_over_the_size_limit_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(validate_mod, "MAX_BYTES", 10)
    check = check_document("notes.txt", b"x" * 11)
    assert not check.ok and "limit" in (check.problem or "")


# --- the upload endpoint --------------------------------------------------------------------
@pytest.fixture
def local_storage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Pin uploads to a temp directory: a local .env may point at a real bucket."""
    monkeypatch.setattr(settings, "r2_endpoint_url", "")
    monkeypatch.setattr(settings, "dev_storage_dir", str(tmp_path))
    return tmp_path


async def _admin_portfolio(client: AsyncClient) -> tuple[dict[str, str], str]:
    token = (
        await client.post("/auth/dev-login", json={"email": "admin@example.com", "as_admin": True})
    ).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    pid = (await client.post("/portfolios", json={"name": "P"}, headers=headers)).json()["id"]
    return headers, str(pid)


async def test_upload_reports_each_file(client: AsyncClient, local_storage: Path) -> None:
    headers, pid = await _admin_portfolio(client)
    files = [
        ("files", ("script.docx", DOCX, "application/octet-stream")),
        ("files", ("rates.pdf", _pdf(2), "application/pdf")),
        ("files", ("broken.pdf", b"%PDF-1.4 junk", "application/pdf")),
        ("files", ("old.doc", b"\xd0\xcf\x11\xe0", "application/msword")),
        ("files", ("notes.txt", b"Always verify the consumer.", "text/plain")),
    ]
    resp = await client.post(f"/portfolios/{pid}/kb/upload", files=files, headers=headers)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert sorted(d["filename"] for d in body["added"]) == ["notes.txt", "rates.pdf", "script.docx"]
    rejected = {r["filename"]: r["reason"] for r in body["rejected"]}
    assert set(rejected) == {"broken.pdf", "old.doc"}
    assert "damaged" in rejected["broken.pdf"]
    assert ".doc files can't be read" in rejected["old.doc"]
    assert body["warnings"] == []

    listing = (await client.get(f"/portfolios/{pid}/kb", headers=headers)).json()
    kinds = {d["filename"]: d["kind"] for d in listing}
    assert kinds["script.docx"] == "Word" and kinds["rates.pdf"] == "PDF"
    assert all(d["ai_readable"] for d in listing)
    assert [d["page_count"] for d in listing if d["filename"] == "rates.pdf"] == [2]

    # The ORIGINAL bytes are stored — nothing converted.
    async with session_scope() as s:
        doc = await s.scalar(select(Document).where(Document.filename == "script.docx"))
        assert doc is not None and doc.text is None
        key = doc.r2_uri
    assert await build_storage(settings).get_kb_bytes(key) == DOCX


async def test_ai_read_check_refuses_and_warns(
    client: AsyncClient, local_storage: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The model's verdict refuses a file it cannot read; a check that could not run only
    warns, so an AI outage never stops an admin managing the knowledge base."""
    headers, pid = await _admin_portfolio(client)
    seen_models: list[str] = []

    async def fake_check(*, client: object, model: str, data: bytes, mime_type: str) -> str | None:
        seen_models.append(model)
        if data == b"BLANK":
            return "The AI couldn't read this document: it is blank."
        if data == b"OUTAGE":
            raise CheckUnavailable("rate limited")
        return None

    async def _client() -> object:
        return object()

    monkeypatch.setattr(kb_api, "get_gemini_client", _client)
    monkeypatch.setattr(kb_api, "ai_read_check", fake_check)
    files = [
        ("files", ("blank.txt", b"BLANK", "text/plain")),
        ("files", ("fine.txt", b"fine", "text/plain")),
        ("files", ("later.txt", b"OUTAGE", "text/plain")),
    ]
    body = (await client.post(f"/portfolios/{pid}/kb/upload", files=files, headers=headers)).json()
    assert [d["filename"] for d in body["added"]] == ["fine.txt", "later.txt"]
    assert body["rejected"] == [
        {"filename": "blank.txt", "reason": "The AI couldn't read this document: it is blank."}
    ]
    assert len(body["warnings"]) == 1 and body["warnings"][0].startswith("later.txt: added")
    # The check uses the process's own model.
    assert set(seen_models) == {"gemini-helium"}


async def test_a_legacy_document_of_an_unreadable_type_is_flagged(
    client: AsyncClient, local_storage: Path
) -> None:
    headers, pid = await _admin_portfolio(client)
    async with session_scope() as s:
        s.add(Document(
            portfolio_id=uuid.UUID(pid), r2_uri=f"{pid}/x.doc", filename="old.doc",
            sha256="a" * 64,
        ))
    listing = (await client.get(f"/portfolios/{pid}/kb", headers=headers)).json()
    old = [d for d in listing if d["filename"] == "old.doc"]
    assert old and old[0]["ai_readable"] is False and old[0]["kind"] is None
    # The seeded starter documents are text the AI can read.
    assert all(d["ai_readable"] for d in listing if d["filename"] != "old.doc")


async def test_deleting_a_document_removes_its_file(
    client: AsyncClient, local_storage: Path
) -> None:
    headers, pid = await _admin_portfolio(client)
    files = [("files", ("notes.txt", b"Verify first.", "text/plain"))]
    added = (await client.post(f"/portfolios/{pid}/kb/upload", files=files, headers=headers)).json()
    doc_id = added["added"][0]["id"]
    async with session_scope() as s:
        key = (await s.get(Document, uuid.UUID(doc_id))).r2_uri  # type: ignore[union-attr]
    assert await build_storage(settings).get_kb_bytes(key)
    gone = await client.delete(f"/portfolios/{pid}/kb/{doc_id}", headers=headers)
    assert gone.status_code == 204
    assert not await build_storage(settings).get_kb_bytes(key)


async def test_the_old_presign_route_is_gone(client: AsyncClient) -> None:
    """Registering a document without its bytes would skip every check above."""
    headers, pid = await _admin_portfolio(client)
    resp = await client.post(
        f"/portfolios/{pid}/kb:presign", json={"files": [{"filename": "a.pdf"}]}, headers=headers
    )
    assert resp.status_code in (404, 405)


# --- the per-job attacher -------------------------------------------------------------------
class _Uploader:
    def __init__(self, *, fail: bool = False) -> None:
        self.uploads: list[str] = []
        self._fail = fail

    async def upload(self, data: bytes, mime_type: str) -> AudioRef:
        if self._fail:
            raise RuntimeError("file store unavailable")
        self.uploads.append(mime_type)
        n = len(self.uploads)
        return AudioRef(None, mime_type, file_uri=f"https://files/{n}", file_name=f"files/{n}")

    async def delete(self, file_name: str) -> None:  # pragma: no cover — never called for KB
        raise AssertionError("knowledge-base files are reused, not deleted per job")


async def _portfolio_with_docs(storage: FakeStorage) -> tuple[uuid.UUID, list[uuid.UUID]]:
    async with session_scope() as s:
        p = Portfolio(name="P")
        s.add(p)
        await s.flush()
        docs = [
            Document(portfolio_id=p.id, r2_uri=f"{p.id}/a.pdf", filename="Rates.pdf",
                     sha256=sha256_hex(b"pdf")),
            Document(portfolio_id=p.id, r2_uri="seed://everest/process.md", filename=None,
                     sha256=sha256_hex("Process"), text="Process"),
            Document(portfolio_id=p.id, r2_uri=f"{p.id}/b.doc", filename="Old.doc",
                     sha256=sha256_hex(b"doc")),
            Document(portfolio_id=p.id, r2_uri=f"{p.id}/c.docx", filename="Missing.docx",
                     sha256=sha256_hex(b"missing")),
        ]
        # One transaction gives every row the same created_at, which would leave their order
        # to the random ids. Space them out so the order is the upload order, as in real use.
        start = datetime(2026, 1, 1, tzinfo=UTC)
        for i, d in enumerate(docs):
            d.created_at = start + timedelta(minutes=i)
        s.add_all(docs)
        await s.flush()
        ids = [d.id for d in docs]
    storage.kb[f"{p.id}/a.pdf"] = _pdf(1)
    storage.kb[f"{p.id}/b.doc"] = b"old"
    return p.id, ids


@pytest.mark.usefixtures("db_ready")
async def test_documents_are_attached_as_files_and_reused_for_a_day() -> None:
    storage = FakeStorage()
    pid, _ids = await _portfolio_with_docs(storage)
    uploader = _Uploader()
    now = [0.0]
    attacher = KbAttacher(storage=storage, uploader=uploader, clock=lambda: now[0])

    async with session_scope() as s:
        kb = await attacher.resolve(s, pid)
    assert kb is not None
    # The unreadable legacy type and the document whose file is missing are left out.
    assert kb.names == ["Rates.pdf", "process.md"]
    assert [f.mime_type for f in kb.files] == ["application/pdf", "text/plain"]
    assert all(f.file_uri and f.data is None for f in kb.files)
    assert len(uploader.uploads) == 2

    now[0] = 23 * 3600.0  # the next job, the same day: nothing is uploaded again
    async with session_scope() as s:
        again = await attacher.resolve(s, pid)
    assert again is not None and len(uploader.uploads) == 2
    assert [f.file_uri for f in again.files] == [f.file_uri for f in kb.files]

    now[0] = 25 * 3600.0  # past the reuse window: uploaded afresh before the store expires it
    async with session_scope() as s:
        await attacher.resolve(s, pid)
    assert len(uploader.uploads) == 4


@pytest.mark.usefixtures("db_ready")
async def test_only_the_selected_documents_are_attached() -> None:
    storage = FakeStorage()
    pid, ids = await _portfolio_with_docs(storage)
    async with session_scope() as s:
        kb = await KbAttacher(storage=storage, uploader=None).resolve(s, pid, [ids[0]])
    assert kb is not None and kb.names == ["Rates.pdf"]
    # No file store configured: the bytes go inline.
    assert kb.files[0].data == storage.kb[f"{pid}/a.pdf"]


@pytest.mark.usefixtures("db_ready")
async def test_a_file_store_failure_falls_back_to_inline_bytes() -> None:
    storage = FakeStorage()
    pid, ids = await _portfolio_with_docs(storage)
    async with session_scope() as s:
        kb = await KbAttacher(storage=storage, uploader=_Uploader(fail=True)).resolve(
            s, pid, [ids[0]]
        )
    assert kb is not None and kb.files[0].data and kb.files[0].file_uri is None


@pytest.mark.usefixtures("db_ready")
async def test_a_storage_error_is_retried_not_skipped() -> None:
    """A missing file is left out; a storage failure must not silently drop the KB."""
    from app.ratelimit.backoff import RetryableError

    class _Broken(FakeStorage):
        async def get_kb_bytes(self, key: str) -> bytes | None:
            raise PermissionError("AccessDenied")

    storage = _Broken()
    pid, ids = await _portfolio_with_docs(storage)
    with pytest.raises(RetryableError, match="Rates.pdf"):
        async with session_scope() as s:
            await KbAttacher(storage=storage, uploader=None).resolve(s, pid, [ids[0]])


# --- what the model is told, and the errors people see -----------------------------------
_KB = KnowledgeBase((
    KbFile(name="Rates.pdf", mime_type="application/pdf", file_uri="https://files/1"),
    KbFile(
        name="Script.docx",
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        data=b"x",
    ),
))


def test_each_document_is_labelled_before_it_is_attached() -> None:
    parts = _KB.parts()
    assert len(parts) == 4
    assert parts[0].text == "KNOWLEDGE BASE DOCUMENT 1: Rates.pdf"
    assert parts[1].file_data is not None and parts[3].inline_data is not None
    assert "(1. Rates.pdf; 2. Script.docx)" in kb_note(_KB)
    assert kb_note(None) == "" and kb_note(KnowledgeBase(())) == ""


def test_a_refused_document_becomes_a_plain_message() -> None:
    exc = RuntimeError(
        "400 INVALID_ARGUMENT. Unable to process input: the file or media data is empty, "
        "corrupted, or malformed."
    )
    msg = explain_media_error(exc, kb=_KB, has_audio=True)
    assert msg is not None
    assert "Rates.pdf; Script.docx" in msg and "Re-upload" in msg
    no_kb = explain_media_error(exc, kb=None, has_audio=True)
    assert no_kb is not None and "recording" in no_kb
    too_big = RuntimeError("The input token count (1200000) exceeds the maximum number of tokens")
    assert "too large" in (explain_media_error(too_big, kb=_KB, has_audio=True) or "")
    assert explain_media_error(RuntimeError("quota exceeded"), kb=_KB, has_audio=True) is None


async def test_a_new_process_starts_with_an_empty_knowledge_base(client: AsyncClient) -> None:
    # Every KB document goes to the AI with every call, so nothing is added that an admin
    # did not upload for this process.
    headers, pid = await _admin_portfolio(client)
    assert (await client.get(f"/portfolios/{pid}/kb", headers=headers)).json() == []
