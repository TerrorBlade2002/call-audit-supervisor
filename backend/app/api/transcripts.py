"""Transcripts: the log of stored transcripts, and one call's transcript three ways.

* JSON  — the turns (who said what, when), for the in-app transcript viewer.
* HTML  — a standalone, readable page to download or print.
* .txt  — the plain diarized text.

Transcripts live in the transcripts bucket and are fetched on demand. Once retention has
removed a call's media these return 410 Gone with the reason.
"""

from __future__ import annotations

import html
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import AuthContext, authorize
from app.config import settings
from app.db import get_session
from app.models import Agent, Call, CallAudit
from app.processing import NO_TRANSCRIPT_DETAIL, NO_TRANSCRIPTION
from app.rbac import Action
from app.retention import MEDIA_PURGED_DETAIL
from app.schemas import TranscriptLogOut
from app.storage import build_storage
from app.stt import Transcript

router = APIRouter(tags=["transcripts"])


class TranscriptTurnOut(BaseModel):
    speaker: str  # the diarization label ("A", "B")
    role: str  # "Agent" / "Customer" when known, otherwise "Speaker A"
    is_agent: bool = False
    start_sec: float
    end_sec: float
    text: str


class TranscriptOut(BaseModel):
    call_id: uuid.UUID
    original_filename: str | None = None
    agent_name: str | None = None
    uploaded_at: datetime
    duration_sec: float | None = None
    speakers_named: bool = False  # True when Agent / Customer could be told apart
    turns: list[TranscriptTurnOut]


def _transcript_to_text(t: Transcript, roles: dict[str, str] | None = None) -> str:
    if t.utterances:
        names = roles or {}
        return "\n".join(
            f"[{names.get(u.speaker, u.speaker)} @ {u.start_sec:.0f}s] {u.text}"
            for u in t.utterances
        )
    return t.text


def speaker_roles(t: Transcript, agent_speaker: str | None) -> tuple[dict[str, str], bool]:
    """Name the diarization labels. The QA audit records which label is the agent; with
    exactly two speakers the other one is the customer. Without that, labels stay neutral."""
    speakers: list[str] = []
    for u in t.utterances:
        if u.speaker not in speakers:
            speakers.append(u.speaker)
    agent = (agent_speaker or "").strip().upper()
    known = bool(agent) and any(s.strip().upper() == agent for s in speakers)
    roles: dict[str, str] = {}
    for s in speakers:
        if known and s.strip().upper() == agent:
            roles[s] = "Agent"
        elif known and len(speakers) == 2:
            roles[s] = "Customer"
        else:
            roles[s] = _neutral_label(s)
    return roles, known


def _neutral_label(speaker: str) -> str:
    """"A" -> "Speaker A". A label that is already a word ("Agent") is shown as it is."""
    label = speaker.strip()
    if not label:
        return "Speaker"
    return f"Speaker {label}" if len(label) <= 2 else label


def _clock(sec: float) -> str:
    whole = max(int(sec), 0)
    return f"{whole // 60}:{whole % 60:02d}"


async def _load(
    session: AsyncSession, pid: uuid.UUID, call_id: uuid.UUID
) -> tuple[Call, str | None, Transcript, dict[str, str], bool]:
    row = (
        await session.execute(
            select(Call, Agent.name, CallAudit.feedback)
            .join(Agent, Agent.id == Call.agent_id, isouter=True)
            .join(CallAudit, CallAudit.call_id == Call.id, isouter=True)
            .where(Call.id == call_id, Call.portfolio_id == pid)
        )
    ).first()
    call = row[0] if row is not None else None
    if call is not None and call.media_purged_at is not None:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=MEDIA_PURGED_DETAIL)
    if call is not None and call.r2_transcript_uri is None and (
        call.transcription_model == NO_TRANSCRIPTION
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NO_TRANSCRIPT_DETAIL)
    if row is None or call is None or call.r2_transcript_uri is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no transcript")
    transcript = await build_storage(settings).get_transcript(call_id)
    feedback = row[2] or {}
    roles, known = speaker_roles(transcript, str(feedback.get("agent_speaker") or ""))
    return call, row[1], transcript, roles, known


@router.get("/portfolios/{pid}/transcripts", response_model=list[TranscriptLogOut])
async def list_transcripts(
    pid: uuid.UUID,
    _ctx: Annotated[AuthContext, Depends(authorize(Action.INSIGHTS_VIEW))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[TranscriptLogOut]:
    """Every call that still has a stored transcript, newest first."""
    rows = (
        await session.execute(
            select(
                Call.id, Agent.name, Call.created_at, Call.original_filename, Call.duration_sec
            )
            .join(Agent, Agent.id == Call.agent_id, isouter=True)
            .where(Call.portfolio_id == pid, Call.r2_transcript_uri.isnot(None))
            .order_by(Call.created_at.desc())
        )
    ).all()
    return [
        TranscriptLogOut(
            call_id=c, agent_name=a, created_at=t, original_filename=name, duration_sec=dur
        )
        for c, a, t, name, dur in rows
    ]


@router.get("/portfolios/{pid}/calls/{call_id}/transcript", response_model=TranscriptOut)
async def get_transcript(
    pid: uuid.UUID,
    call_id: uuid.UUID,
    _ctx: Annotated[AuthContext, Depends(authorize(Action.INSIGHTS_VIEW))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> TranscriptOut:
    """One call's transcript as turns: who said what, and when."""
    call, agent_name, transcript, roles, known = await _load(session, pid, call_id)
    turns = [
        TranscriptTurnOut(
            speaker=u.speaker,
            role=roles.get(u.speaker, _neutral_label(u.speaker)),
            is_agent=roles.get(u.speaker) == "Agent",
            start_sec=u.start_sec,
            end_sec=u.end_sec,
            text=u.text,
        )
        for u in transcript.utterances
    ]
    if not turns and transcript.text:
        turns = [
            TranscriptTurnOut(
                speaker="", role="Transcript", start_sec=0.0, end_sec=0.0, text=transcript.text
            )
        ]
    return TranscriptOut(
        call_id=call.id,
        original_filename=call.original_filename,
        agent_name=agent_name,
        uploaded_at=call.created_at,
        duration_sec=transcript.duration_sec or call.duration_sec,
        speakers_named=known,
        turns=turns,
    )


_HTML_STYLE = """
body{font:15px/1.55 -apple-system,'Segoe UI',Roboto,Arial,sans-serif;color:#1f2937;
     max-width:820px;margin:32px auto;padding:0 20px;background:#fff}
h1{font-size:20px;margin:0 0 4px;color:#3a2417;word-break:break-word}
.meta{color:#6b7280;font-size:13px;margin-bottom:22px}
.turn{display:grid;grid-template-columns:92px 1fr;gap:12px;padding:9px 0;
      border-top:1px solid #eef0f3}
.who{font-weight:600;font-size:13px}
.who small{display:block;font-weight:400;color:#9ca3af;font-variant-numeric:tabular-nums}
.agent .who{color:#8c3a55}.other .who{color:#1d4ed8}
.text{white-space:pre-wrap}
.foot{margin-top:26px;color:#9ca3af;font-size:12px}
@media print{body{margin:0}}
"""


def render_transcript_html(
    *,
    title: str,
    agent_name: str | None,
    uploaded_at: datetime,
    duration_sec: float | None,
    transcript: Transcript,
    roles: dict[str, str],
) -> str:
    """A standalone transcript page. Everything from the call is escaped."""
    meta = [f"Uploaded {uploaded_at.astimezone(UTC):%Y-%m-%d %H:%M} UTC"]
    if agent_name:
        meta.insert(0, f"Agent / folder: {html.escape(agent_name)}")
    if duration_sec:
        meta.append(f"Duration {_clock(duration_sec)}")
    rows = []
    for u in transcript.utterances:
        role = roles.get(u.speaker, _neutral_label(u.speaker))
        css = "agent" if role == "Agent" else "other"
        rows.append(
            f'<div class="turn {css}"><div class="who">{html.escape(role)}'
            f"<small>{_clock(u.start_sec)}</small></div>"
            f'<div class="text">{html.escape(u.text)}</div></div>'
        )
    if not rows and transcript.text:
        rows.append(f'<div class="text">{html.escape(transcript.text)}</div>')
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>Transcript — {html.escape(title)}</title><style>{_HTML_STYLE}</style></head>"
        f"<body><h1>{html.escape(title)}</h1>"
        f'<div class="meta">{" · ".join(meta)}</div>'
        f'{"".join(rows)}'
        '<div class="foot">Transcribed automatically. Speaker labels and wording can contain '
        "errors; the recording is the record.</div></body></html>"
    )


def _file_stem(call: Call) -> str:
    name = (call.original_filename or "").rsplit(".", 1)[0]
    safe = "".join(ch if ch.isalnum() or ch in "-_ ." else "_" for ch in name).strip()
    return safe[:80] or f"transcript_{str(call.id)[:8]}"


@router.get("/portfolios/{pid}/calls/{call_id}/transcript.html")
async def download_transcript_html(
    pid: uuid.UUID,
    call_id: uuid.UUID,
    _ctx: Annotated[AuthContext, Depends(authorize(Action.INSIGHTS_VIEW))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    """The transcript as a standalone HTML page (who said what, with timestamps)."""
    call, agent_name, transcript, roles, _known = await _load(session, pid, call_id)
    page = render_transcript_html(
        title=call.original_filename or f"Call {str(call.id)[:8]}",
        agent_name=agent_name,
        uploaded_at=call.created_at,
        duration_sec=transcript.duration_sec or call.duration_sec,
        transcript=transcript,
        roles=roles,
    )
    return Response(
        content=page,
        media_type="text/html; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{_file_stem(call)}_transcript.html"'
        },
    )


@router.get("/portfolios/{pid}/calls/{call_id}/transcript.txt")
async def download_transcript(
    pid: uuid.UUID,
    call_id: uuid.UUID,
    _ctx: Annotated[AuthContext, Depends(authorize(Action.INSIGHTS_VIEW))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    """The diarized transcript as a .txt download."""
    call, _agent_name, transcript, roles, known = await _load(session, pid, call_id)
    return Response(
        content=_transcript_to_text(transcript, roles if known else None),
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{_file_stem(call)}_transcript.txt"'
        },
    )
