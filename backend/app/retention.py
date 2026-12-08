"""Retention sweep (FR4): purge recordings + transcripts older than N days. KEEP the results.

What ages out is the *media* — the recording and the transcript, which are the sensitive,
bulky part. What stays is everything derived from them: the call row, its detailed report,
its QA score, the short audit and feedback. Managers need to look back at an agent's month or
quarter, and an incentive score has to remain explainable long after the audio is gone.

So the sweep deletes a call's recording + transcript objects (and the rendered report file,
which is re-rendered on demand from the database), then stamps ``media_purged_at`` on the
call. Nothing is removed from the database. Deleting a call outright remains an explicit
user action (the delete button), not something retention does.

R2 native lifecycle rules are the ideal mechanism for the objects (zero compute), but our
object-scoped R2 token can't set bucket lifecycle, so the purge is enforced from the app.

The knowledge base is exempt: it's reference data, kept forever.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Call
from app.storage import StorageService

log = structlog.get_logger("retention")

#: Shown wherever a user asks for media that retention has already removed.
MEDIA_PURGED_DETAIL = (
    "The recording and transcript for this call were removed under the retention policy. "
    "The audit, score and feedback are kept."
)


async def run_once(
    session: AsyncSession,
    *,
    storage: StorageService,
    cutoff_days: int,
    batch: int = 200,
    now_fn: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    """Purge the media of one batch of calls older than ``cutoff_days``.

    Returns the number of calls whose media was purged. Idempotent: a call is picked up only
    while ``media_purged_at`` is NULL, so each call is purged exactly once.
    """
    now = now_fn()
    cutoff = now - timedelta(days=cutoff_days)
    calls = list(
        await session.scalars(
            select(Call)
            .where(Call.created_at < cutoff, Call.media_purged_at.is_(None))
            .order_by(Call.created_at)
            .limit(batch)
        )
    )

    purged = 0
    for call in calls:
        # Best-effort, idempotent object deletes: a missing object is not an error.
        await storage.delete_recording(call.r2_audio_uri)
        await storage.delete_transcript(call.id)
        await storage.delete_report(call.id)  # rendered file only; re-rendered on demand
        call.r2_transcript_uri = None  # nothing left to download
        call.media_purged_at = now
        purged += 1
    if purged:
        await session.commit()
        log.info("retention.media_purged", count=purged, cutoff_days=cutoff_days)
    return purged
