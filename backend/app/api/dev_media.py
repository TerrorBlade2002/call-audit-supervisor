"""Local development only: serve recordings kept on local disk, so the audit page's player
can be tried without R2.

In production recordings live in R2 and the browser plays them from a short-lived signed
link; this router is never mounted there (see ``enabled``). It needs no sign-in, which is
acceptable only because it exists solely on a developer's own machine, serving files from
the local dev storage folder.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import FileResponse

from app.config import Settings, settings

router = APIRouter(include_in_schema=False)

#: Where LocalDiskStorage.presign_audio_get points the browser.
DEV_RECORDINGS_PATH = "/_dev/recordings"


def enabled(cfg: Settings) -> bool:
    """Only outside production, and only when recordings are on local disk (no R2)."""
    return cfg.env != "production" and not cfg.r2_endpoint_url


@router.get(DEV_RECORDINGS_PATH + "/{key:path}")
async def dev_recording(key: str) -> FileResponse:
    base = (Path(settings.dev_storage_dir) / "recordings").resolve()
    path = (base / key).resolve()
    if not path.is_relative_to(base) or not path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    # FileResponse answers byte-range requests, which the player needs to jump to a time.
    return FileResponse(path)
