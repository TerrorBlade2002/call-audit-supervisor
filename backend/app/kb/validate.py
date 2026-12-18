"""Upload-time checks that a knowledge-base file is one the AI can actually read.

A corrupt file is accepted by Google's file store and even gets a token count, then fails (or
is silently reported as unreadable) only when a call is audited. So the file is opened here
first, and anything wrong is reported to the person uploading it, in plain words, before it
is saved. Pure functions over bytes: no network, no storage.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass

from app.kb.formats import (
    CSV,
    DOCX,
    MAX_BYTES,
    MAX_PDF_PAGES,
    MD,
    PDF,
    PPTX,
    SUPPORTED_SUMMARY,
    TXT,
    XLSX,
    extension,
    kind_for,
    mime_for,
)

# The part every valid Office Open XML file of that type contains.
_OOXML_MAIN_PART = {
    DOCX: "word/document.xml",
    XLSX: "xl/workbook.xml",
    PPTX: "ppt/presentation.xml",
}
# Password-protected Office files are not zip packages but OLE compound files.
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


@dataclass(frozen=True)
class DocCheck:
    """The outcome of checking one file. ``problem`` is None when the file is usable."""

    mime_type: str | None
    problem: str | None = None
    page_count: int | None = None

    @property
    def ok(self) -> bool:
        return self.problem is None


def check_document(filename: str, data: bytes) -> DocCheck:
    """Check that ``data`` is a readable file of a supported type, judged by its name."""
    mime = mime_for(filename)
    if filename.startswith("~$"):
        # Office writes "~$name" lock files next to an open document; they are often picked
        # up by mistake when a whole folder is selected.
        return DocCheck(
            mime,
            "This is a temporary lock file Office creates while a document is open, not the "
            "document itself. Upload the file without '~$' at the start of its name.",
        )
    if mime is None:
        ext = extension(filename) or "(no extension)"
        return DocCheck(
            None,
            f"{ext} files can't be read by the AI. Save it as {SUPPORTED_SUMMARY} and "
            "upload it again.",
        )
    if not data:
        return DocCheck(mime, "The file is empty.")
    if len(data) > MAX_BYTES:
        size_mb = len(data) / (1024 * 1024)
        return DocCheck(
            mime,
            f"The file is {size_mb:.0f} MB; the limit is {MAX_BYTES // (1024 * 1024)} MB. "
            "Split it into smaller files.",
        )
    if mime == PDF:
        return _check_pdf(data)
    if mime in _OOXML_MAIN_PART:
        return _check_ooxml(mime, data)
    if mime in (TXT, MD, CSV):
        return _check_text(mime, data)
    return DocCheck(mime)  # pragma: no cover — every supported type is handled above


def _check_pdf(data: bytes) -> DocCheck:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            return DocCheck(
                PDF,
                "The PDF is password-protected. Remove the password and upload it again.",
            )
        pages = len(reader.pages)
    except Exception:  # noqa: BLE001 — any parse failure means the AI can't read it either
        return DocCheck(
            PDF,
            "The PDF couldn't be opened; it may be damaged. Re-export it and upload it again.",
        )
    if pages == 0:
        return DocCheck(PDF, "The PDF has no pages.")
    if pages > MAX_PDF_PAGES:
        return DocCheck(
            PDF,
            f"The PDF has {pages} pages; the limit is {MAX_PDF_PAGES}. Split it into "
            "smaller files.",
            page_count=pages,
        )
    return DocCheck(PDF, page_count=pages)


def _check_ooxml(mime: str, data: bytes) -> DocCheck:
    kind = kind_for({DOCX: "x.docx", XLSX: "x.xlsx", PPTX: "x.pptx"}[mime])
    if data.startswith(_OLE_MAGIC):
        return DocCheck(
            mime,
            f"The {kind} file is password-protected (or saved in an old format). Remove the "
            "password, save it again as a current-format file, and upload it again.",
        )
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as package:
            names = set(package.namelist())
            bad = package.testzip()
    except zipfile.BadZipFile:
        names, bad = set(), None
    if _OOXML_MAIN_PART[mime] not in names or bad is not None:
        return DocCheck(
            mime,
            f"This isn't a valid {kind} file; it may be damaged. Open it in {kind}, save "
            "it again, and upload it again.",
        )
    return DocCheck(mime)


def _check_text(mime: str, data: bytes) -> DocCheck:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return DocCheck(
            mime,
            "The text file isn't UTF-8 text. Save it with UTF-8 encoding and upload it again.",
        )
    if not text.strip():
        return DocCheck(mime, "The file has no text in it.")
    return DocCheck(mime)
