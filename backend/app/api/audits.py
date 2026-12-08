"""Stored call audits: the per-process dashboard, one call's short audit, and the export.

The dashboard table, its KPI tiles and the CSV all take the same filters and go through the
same query layer, so the numbers on screen and the numbers in the export cannot disagree.
"""

from __future__ import annotations

import csv
import io
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import csv_safe
from app.audit import record_audit
from app.authz import AuthContext, authorize
from app.config import settings
from app.db import get_session
from app.models import Agent, Call, Portfolio
from app.pagination import Page, set_page_headers
from app.rbac import Action, is_allowed
from app.retention import MEDIA_PURGED_DETAIL
from app.schemas import DownloadUrlOut
from app.scorecards import export, queries
from app.scorecards.queries import AuditFilter
from app.scorecards.reapply import NoScorecardInUse, reapply
from app.scorecards.schemas import (
    AuditDetailOut,
    AuditRowOut,
    AuditStatsOut,
    ObjectionLogRowOut,
    ReapplyIn,
    ReapplyOut,
)
from app.storage import StorageService, build_storage

router = APIRouter(tags=["audits"])

# Module-level so tests can monkeypatch. R2 in prod; shared local-disk in dev.
_storage: StorageService = build_storage(settings)

EXPORT_MAX_ROWS = 5000
OBJECTION_LOG_MAX_CALLS = 1000


def _parse_day(raw: str | None, name: str) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"{name} must be YYYY-MM-DD"
        ) from exc


def build_filter(
    pid: uuid.UUID,
    *,
    days: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    tz_offset: int = 0,
    agent_id: uuid.UUID | None = None,
    result: str | None = None,
    q: str | None = None,
    call_type: str | None = None,
) -> AuditFilter:
    """Turn the dashboard's filter controls into the query filter.

    ``days`` is a rolling window ("last 7 days"). Otherwise ``date_from`` / ``date_to`` are
    calendar days in the viewer's timezone, both inclusive; ``tz_offset`` is the browser's
    ``getTimezoneOffset()`` (minutes to add to local time to get UTC) so that "today" means
    the viewer's today rather than UTC's.
    """
    start: datetime | None = None
    end: datetime | None = None
    if days is not None:
        start = datetime.now(UTC) - timedelta(days=days)
    else:
        shift = timedelta(minutes=max(-840, min(840, tz_offset)))
        first = _parse_day(date_from, "date_from")
        last = _parse_day(date_to, "date_to")
        if first is not None:
            start = datetime.combine(first, time.min, tzinfo=UTC) + shift
        if last is not None:
            end = datetime.combine(last + timedelta(days=1), time.min, tzinfo=UTC) + shift
    if result and result.upper() not in queries.RESULTS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="unknown result")
    return AuditFilter(
        portfolio_id=pid,
        date_from=start,
        date_to=end,
        agent_id=agent_id,
        result=result.upper() if result else None,
        q=q,
        call_type=(call_type or "").strip()[:80] or None,
    )


def scope_label(
    *, days: int | None, date_from: str | None, date_to: str | None
) -> str:
    if days is not None:
        return f"last {days} days"
    if date_from and date_to:
        return f"{date_from[:10]} to {date_to[:10]}"
    if date_from:
        return f"since {date_from[:10]}"
    if date_to:
        return f"up to {date_to[:10]}"
    return "all time"


@router.get("/portfolios/{pid}/audits", response_model=list[AuditRowOut])
async def list_audits(
    pid: uuid.UUID,
    _ctx: Annotated[AuthContext, Depends(authorize(Action.INSIGHTS_VIEW))],
    session: Annotated[AsyncSession, Depends(get_session)],
    response: Response,
    page: Annotated[Page, Depends(Page.params)],
    days: Annotated[int | None, Query(ge=1, le=3650)] = None,
    date_from: str | None = None,
    date_to: str | None = None,
    tz_offset: int = 0,
    agent_id: uuid.UUID | None = None,
    result: str | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    call_type: Annotated[str | None, Query(max_length=80)] = None,
    sort: str = "date",
    dir: str = "desc",  # noqa: A002 — the query-string name the client sends
) -> list[AuditRowOut]:
    """The dashboard table: one row per audited call, filtered, sorted and paged."""
    f = build_filter(
        pid, days=days, date_from=date_from, date_to=date_to, tz_offset=tz_offset,
        agent_id=agent_id, result=result, q=q, call_type=call_type,
    )
    rows, total = await queries.list_rows(
        session, f,
        sort=sort if sort in queries.SORTS else "date",
        descending=dir.lower() != "asc",
        limit=page.limit, offset=page.offset,
    )
    set_page_headers(response, total, page)
    return [AuditRowOut(**row) for row in rows]


@router.get("/portfolios/{pid}/audits/stats", response_model=AuditStatsOut)
async def audit_stats(
    pid: uuid.UUID,
    _ctx: Annotated[AuthContext, Depends(authorize(Action.INSIGHTS_VIEW))],
    session: Annotated[AsyncSession, Depends(get_session)],
    days: Annotated[int | None, Query(ge=1, le=3650)] = None,
    date_from: str | None = None,
    date_to: str | None = None,
    tz_offset: int = 0,
    agent_id: uuid.UUID | None = None,
    result: str | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    call_type: Annotated[str | None, Query(max_length=80)] = None,
) -> AuditStatsOut:
    """KPI tiles, per-agent breakdown and daily trend for the same filtered set."""
    f = build_filter(
        pid, days=days, date_from=date_from, date_to=date_to, tz_offset=tz_offset,
        agent_id=agent_id, result=result, q=q, call_type=call_type,
    )
    stats = await queries.stats(session, f)
    stats["call_types"] = await queries.call_type_breakdown(session, f)
    return AuditStatsOut(**stats)


def _result_label(row: dict[str, Any]) -> str:
    if row["passed"] is None:
        return "Not scored"
    return "Pass" if row["passed"] else "Below pass mark"


def _summary_csv(details: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Recording", "Uploaded (UTC)", "Agent", "Call type", "Score %", "Result",
            "Pass mark %", "Points awarded", "Points possible", "HRD failed", "HRD checked",
            "HRD failure %",
            "Call outcome", "Summary", "Did well", "Do instead", "Objections",
            "Objections not handled well", "Scorecard", "Call ID",
        ]
    )
    for d in details:
        improve = " | ".join(
            f"{p.get('issue', '')} -> {p.get('instead', '')}" for p in d["improve"]
        )
        objections = d["objections"]
        writer.writerow(
            [
                csv_safe(d["original_filename"]) or "",
                d["uploaded_at"].astimezone(UTC).strftime("%Y-%m-%d %H:%M"),
                csv_safe(d["agent_name"]) or "",
                csv_safe(d.get("call_type")) or "Not classified",
                "" if d["score_pct"] is None else d["score_pct"],
                _result_label(d),
                d["pass_threshold"],
                d["points_awarded"],
                d["points_possible"],
                d["hrd_failed"],
                d["hrd_total"],
                "" if d["hrd_fail_pct"] is None else d["hrd_fail_pct"],
                csv_safe(d["call_outcome"]) or "",
                csv_safe(d["executive_summary"]) or "",
                csv_safe(" | ".join(d["did_well"])) or "",
                csv_safe(improve) or "",
                len(objections),
                sum(1 for o in objections if str(o.get("handling", "")).upper() != "WELL"),
                csv_safe(
                    f"{d['scorecard_name']} v{d['scorecard_version']}"
                    if d["scorecard_name"] else ""
                ) or "",
                str(d["call_id"]),
            ]
        )
    return buf.getvalue()


def _items_csv(details: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "Recording", "Uploaded (UTC)", "Agent", "Call score %", "Item", "Severity", "Type",
            "Points available", "Outcome", "Points awarded", "Counted in score", "AI reason",
            "Evidence", "Call ID",
        ]
    )
    for d in details:
        for item in d["items"]:
            writer.writerow(
                [
                    csv_safe(d["original_filename"]) or "",
                    d["uploaded_at"].astimezone(UTC).strftime("%Y-%m-%d %H:%M"),
                    csv_safe(d["agent_name"]) or "",
                    "" if d["score_pct"] is None else d["score_pct"],
                    csv_safe(item["text"]) or "",
                    item["severity"],
                    item["scoring"],
                    item["weight"],
                    item["outcome"],
                    item["awarded"],
                    "yes" if item["possible"] > 0 else "no",
                    csv_safe(item["reason"]) or "",
                    csv_safe(item["evidence_quote"]) or "",
                    str(d["call_id"]),
                ]
            )
    return buf.getvalue()


@router.get("/portfolios/{pid}/audits/export.csv")
async def export_audits(
    pid: uuid.UUID,
    _ctx: Annotated[AuthContext, Depends(authorize(Action.INSIGHTS_VIEW))],
    session: Annotated[AsyncSession, Depends(get_session)],
    days: Annotated[int | None, Query(ge=1, le=3650)] = None,
    date_from: str | None = None,
    date_to: str | None = None,
    tz_offset: int = 0,
    agent_id: uuid.UUID | None = None,
    result: str | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    call_type: Annotated[str | None, Query(max_length=80)] = None,
    sort: str = "date",
    dir: str = "desc",  # noqa: A002
    detail: str = "summary",
) -> Response:
    """Export the filtered audits. ``detail=summary`` is one row per call (score, HRD,
    feedback); ``detail=items`` is one row per call per scorecard item (for incentive maths)."""
    f = build_filter(
        pid, days=days, date_from=date_from, date_to=date_to, tz_offset=tz_offset,
        agent_id=agent_id, result=result, q=q, call_type=call_type,
    )
    rows, _total = await queries.list_rows(
        session, f,
        sort=sort if sort in queries.SORTS else "date",
        descending=dir.lower() != "asc",
        limit=EXPORT_MAX_ROWS, offset=0,
    )
    details: list[dict[str, Any]] = []
    for row in rows:
        full = await queries.audit_detail(session, pid, row["call_id"])
        if full is not None:
            details.append(full)
    by_item = detail.lower() == "items"
    body = _items_csv(details) if by_item else _summary_csv(details)
    name = f"qa_audits_{'items_' if by_item else ''}{datetime.now(UTC):%Y%m%d}.csv"
    return Response(
        # BOM so Excel opens the UTF-8 file with the right encoding.
        content="﻿" + body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


async def _details(
    session: AsyncSession, pid: uuid.UUID, f: AuditFilter, *, sort: str, dir_: str
) -> list[dict[str, Any]]:
    """Every audit matching the filter, in the dashboard's order, with its item lines."""
    rows, _total = await queries.list_rows(
        session, f,
        sort=sort if sort in queries.SORTS else "date",
        descending=dir_.lower() != "asc",
        limit=EXPORT_MAX_ROWS, offset=0,
    )
    details: list[dict[str, Any]] = []
    for row in rows:
        full = await queries.audit_detail(session, pid, row["call_id"])
        if full is not None:
            details.append(full)
    return details


@router.get("/portfolios/{pid}/audits/export.xlsx")
async def export_scorecard_workbook(
    pid: uuid.UUID,
    _ctx: Annotated[AuthContext, Depends(authorize(Action.INSIGHTS_VIEW))],
    session: Annotated[AsyncSession, Depends(get_session)],
    days: Annotated[int | None, Query(ge=1, le=3650)] = None,
    date_from: str | None = None,
    date_to: str | None = None,
    tz_offset: int = 0,
    agent_id: uuid.UUID | None = None,
    result: str | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    call_type: Annotated[str | None, Query(max_length=80)] = None,
    sort: str = "date",
    dir: str = "desc",  # noqa: A002
) -> Response:
    """The scorecard as an Excel workbook: one row per recording, and for every scorecard
    item its outcome, the points awarded and its severity. Same filters as the dashboard."""
    f = build_filter(
        pid, days=days, date_from=date_from, date_to=date_to, tz_offset=tz_offset,
        agent_id=agent_id, result=result, q=q, call_type=call_type,
    )
    details = await _details(session, pid, f, sort=sort, dir_=dir)
    stats = await queries.stats(session, f)
    portfolio = await session.get(Portfolio, pid)
    narrowed = []
    if agent_id is not None:
        agent = await session.get(Agent, agent_id)
        narrowed.append(f"agent / folder: {agent.name if agent else agent_id}")
    if f.result:
        narrowed.append(f"result: {f.result.replace('_', ' ').lower()}")
    if q:
        narrowed.append(f'recording name contains "{q}"')
    if f.call_type:
        label = "not classified" if f.call_type == queries.NOT_CLASSIFIED else f.call_type
        narrowed.append(f"call type: {label}")
    body = export.scorecard_workbook(
        details,
        agents=stats["agents"],
        process=portfolio.name if portfolio else str(pid),
        scope=scope_label(days=days, date_from=date_from, date_to=date_to),
        filters="; ".join(narrowed),
    )
    name = f"qa_scorecard_{datetime.now(UTC):%Y%m%d}.xlsx"
    return Response(
        content=body,
        media_type=export.XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/portfolios/{pid}/audits/objections", response_model=list[ObjectionLogRowOut])
async def list_objections(
    pid: uuid.UUID,
    _ctx: Annotated[AuthContext, Depends(authorize(Action.INSIGHTS_VIEW))],
    session: Annotated[AsyncSession, Depends(get_session)],
    days: Annotated[int | None, Query(ge=1, le=3650)] = None,
    date_from: str | None = None,
    date_to: str | None = None,
    tz_offset: int = 0,
    agent_id: uuid.UUID | None = None,
) -> list[ObjectionLogRowOut]:
    """Objections raised on audited calls, newest call first: what was said, how it was
    handled, what was missing and a rebuttal that works."""
    f = build_filter(
        pid, days=days, date_from=date_from, date_to=date_to, tz_offset=tz_offset,
        agent_id=agent_id,
    )
    rows, _total = await queries.audits_for_digest(
        session, f, limit=OBJECTION_LOG_MAX_CALLS
    )
    out: list[ObjectionLogRowOut] = []
    for audit, call, agent_name in rows:
        for o in (audit.feedback or {}).get("objections") or []:
            out.append(
                ObjectionLogRowOut(
                    call_id=call.id,
                    original_filename=call.original_filename,
                    agent_name=agent_name,
                    uploaded_at=call.created_at,
                    score_pct=audit.score_pct,
                    category=str(o.get("category") or ""),
                    objection=str(o.get("objection") or ""),
                    handling=str(o.get("handling") or "FAILED").upper(),
                    agent_did=str(o.get("agent_did") or ""),
                    missing=str(o.get("missing") or ""),
                    rebuttal=str(o.get("rebuttal") or ""),
                )
            )
    return out


@router.get("/portfolios/{pid}/audits/objections.csv")
async def export_objections(
    pid: uuid.UUID,
    _ctx: Annotated[AuthContext, Depends(authorize(Action.INSIGHTS_VIEW))],
    session: Annotated[AsyncSession, Depends(get_session)],
    days: Annotated[int | None, Query(ge=1, le=3650)] = None,
    date_from: str | None = None,
    date_to: str | None = None,
    tz_offset: int = 0,
    agent_id: uuid.UUID | None = None,
    result: str | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    call_type: Annotated[str | None, Query(max_length=80)] = None,
) -> Response:
    """Every objection raised on the audited calls in scope: its type, how it was handled,
    what was missing and a rebuttal that works. One row per objection."""
    f = build_filter(
        pid, days=days, date_from=date_from, date_to=date_to, tz_offset=tz_offset,
        agent_id=agent_id, result=result, q=q, call_type=call_type,
    )
    details = await _details(session, pid, f, sort="date", dir_="desc")
    name = f"qa_objections_{datetime.now(UTC):%Y%m%d}.csv"
    return Response(
        content="\ufeff" + export.objections_csv(details),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.post("/portfolios/{pid}/audits/reapply", response_model=ReapplyOut)
async def reapply_scorecard(
    pid: uuid.UUID,
    body: ReapplyIn,
    ctx: Annotated[AuthContext, Depends(authorize(Action.CHECKLIST_MANAGE))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ReapplyOut:
    """Bring calls that were already processed onto the scorecard in use, with no re-upload.

    Where only points, severity, scored / monitor-only or the pass mark changed, the score is
    recalculated from the stored outcomes (instant, no AI). Where an item is new or reworded,
    the call is queued for the QA audit alone. ``dry_run`` (the default) only counts."""
    f = build_filter(
        pid, days=body.days, date_from=body.date_from, date_to=body.date_to,
        tz_offset=body.tz_offset, agent_id=body.agent_id, result=body.result, q=body.q,
        call_type=body.call_type,
    )
    try:
        outcome = await reapply(
            session, f, include_unaudited=body.include_unaudited, dry_run=body.dry_run
        )
    except NoScorecardInUse as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No QA scorecard is switched on for this process.",
        ) from exc
    counts = {
        "total": outcome.total, "current": outcome.current, "rescored": outcome.rescored,
        "queued": outcome.queued, "queued_partial": outcome.queued_partial,
        "unaudited": outcome.unaudited,
        "unavailable": outcome.unavailable, "busy": outcome.busy,
    }
    if not body.dry_run:
        await record_audit(
            session, actor_id=ctx.user.id, action="scorecard.reapply", entity="scorecard",
            entity_id=outcome.scorecard.id,
            meta={"version": outcome.scorecard.version, **counts},
        )
        await session.commit()
    return ReapplyOut(
        scorecard_name=outcome.scorecard.name,
        scorecard_version=outcome.scorecard.version,
        dry_run=body.dry_run,
        **counts,
    )


@router.get("/portfolios/{pid}/calls/{call_id}/audit", response_model=AuditDetailOut)
async def get_call_audit(
    pid: uuid.UUID,
    call_id: uuid.UUID,
    ctx: Annotated[AuthContext, Depends(authorize(Action.REPORT_VIEW))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AuditDetailOut:
    """One call's short audit: score, HRD failures, summary, quick feedback, scorecard lines."""
    detail = await queries.audit_detail(session, pid, call_id)
    if detail is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="no audit for this call")
    if not is_allowed(ctx.role, Action.INSIGHTS_VIEW):
        # Tracked metrics are management information, tracked without telling the agent.
        # An agent opening their own audit gets the score and the coaching, not these.
        detail["metrics"] = []
    return AuditDetailOut(**detail)


@router.get(
    "/portfolios/{pid}/calls/{call_id}/recording:download", response_model=DownloadUrlOut
)
async def download_call_recording(
    pid: uuid.UUID,
    call_id: uuid.UUID,
    _ctx: Annotated[AuthContext, Depends(authorize(Action.RECORDING_DOWNLOAD))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> DownloadUrlOut:
    """Short-lived link to the recording. Call-scoped, because a call that only has the
    short audit has no detailed report to hang the report-scoped download on."""
    call = await session.scalar(select(Call).where(Call.id == call_id, Call.portfolio_id == pid))
    if call is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="call not found")
    if call.media_purged_at is not None:
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=MEDIA_PURGED_DETAIL)
    url = _storage.presign_audio_get(call.r2_audio_uri)
    return DownloadUrlOut(url=url, expires_in=settings.r2_presign_ttl_seconds)
