"""Knowledge-base file types the AI can read when they are attached to a request.

Each type here was checked against both offered Gemini models with the request this system
sends (attached file + JSON schema + thinking): the model read a value that appears only
inside a table in the file. Older binary Office formats (.doc, .xls, .ppt) are not on the
list because they were not verified; the upload asks for the newer format instead.
"""

from __future__ import annotations

from pathlib import PurePosixPath

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
TXT = "text/plain"
MD = "text/markdown"
CSV = "text/csv"

#: extension -> (MIME type sent to the AI, kind shown to people)
KB_TYPES: dict[str, tuple[str, str]] = {
    ".pdf": (PDF, "PDF"),
    ".docx": (DOCX, "Word"),
    ".xlsx": (XLSX, "Excel"),
    ".pptx": (PPTX, "PowerPoint"),
    ".txt": (TXT, "Text"),
    ".md": (MD, "Markdown"),
    ".csv": (CSV, "CSV"),
}

#: Shown when a file type is refused.
SUPPORTED_SUMMARY = (
    "PDF, Word (.docx), Excel (.xlsx), PowerPoint (.pptx) or text (.txt, .md, .csv)"
)

#: Gemini's documented ceiling for a PDF is 50 MB / 1,000 pages; the same size cap is applied
#: to every type so one rule covers them all.
MAX_BYTES = 50 * 1024 * 1024
MAX_PDF_PAGES = 1000


def extension(name: str | None) -> str:
    return PurePosixPath(name or "").suffix.lower()


def mime_for(name: str | None) -> str | None:
    """The MIME type to attach a document with, or None when the AI cannot read its type."""
    entry = KB_TYPES.get(extension(name))
    return entry[0] if entry else None


def kind_for(name: str | None) -> str | None:
    entry = KB_TYPES.get(extension(name))
    return entry[1] if entry else None
