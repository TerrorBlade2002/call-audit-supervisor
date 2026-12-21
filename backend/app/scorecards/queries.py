"""Read-side queries over stored audits: the dashboard table, its KPIs, the export, insights.

Every view takes the same ``AuditFilter`` so the KPI tiles, the table under them, the CSV and
the "ask a question" digest always describe exactly the same set of calls.

Everything here reads ``call_audits`` (+ the call row for its name and date). None of it
touches a recording or a transcript, which is why it all keeps working after the 30-day
media purge.
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Agent, Call, CallAudit, CallAuditItem, Report, Scorecard, ScorecardItem
from app.scorecards.service import METRIC, effective_call_types, get_in_use

RESULTS = ("PASS", "FAIL", "HRD_FAIL", "NOT_SCORED")
SORTS = ("date", "score", "hrd", "agent", "filename")
_JUDGED = ("YES", "NO", "PARTIAL")


@dataclass(frozen=True)
class AuditFilter:
    portfolio_id: uuid.UUID
    date_from: datetime | None = None  # inclusive, on the call's upload time
    date_to: datetime | None = None  # exclusive
    agent_id: uuid.UUID | None = None
    result: str | None = None  # one of RESULTS
    q: str | None = None  # recording-name contains
    call_type: str | None = None  # a call type's name, or NOT_CLASSIFIED


NOT_CLASSIFIED = "__none__"  # the call-type filter value for calls that fitted no type


def _conditions(f: AuditFilter) -> list[ColumnElement[bool]]:
    conds: list[ColumnElement[bool]] = [Call.portfolio_id == f.portfolio_id]
    if f.date_from is not None:
        conds.append(Call.created_at >= f.date_from)
    if f.date_to is not None:
        conds.append(Call.created_at < f.date_to)
    if f.agent_id is not None:
        conds.append(Call.agent_id == f.agent_id)
    if f.q:
        needle = f.q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        if needle:
            conds.append(Call.original_filename.ilike(f"%{needle}%", escape="\\"))
    if f.call_type == NOT_CLASSIFIED:
        conds.append(CallAudit.call_type.is_(None))
    elif f.call_type:
        conds.append(CallAudit.call_type == f.call_type)
    result = (f.result or "").upper()
    if result == "PASS":
        conds.append(CallAudit.score_pct >= CallAudit.pass_threshold)
    elif result == "FAIL":
        conds.append(CallAudit.score_pct < CallAudit.pass_threshold)
    elif result == "HRD_FAIL":
        conds.append(CallAudit.hrd_failed > 0)
    elif result == "NOT_SCORED":
        conds.append(CallAudit.score_pct.is_(None))
    return conds


def call_conditions(f: AuditFilter) -> list[ColumnElement[bool]]:
    """The part of the filter that is about the call itself (not its audit)."""
    return _conditions(
        AuditFilter(
            portfolio_id=f.portfolio_id, date_from=f.date_from, date_to=f.date_to,
            agent_id=f.agent_id, q=f.q,
        )
    )


def audit_conditions(f: AuditFilter) -> list[ColumnElement[bool]]:
    """The full filter, for queries that join ``call_audits`` to ``calls``."""
    return _conditions(f)


def _hrd_rate() -> ColumnElement[Any]:
    """Share of the call's scored HRD items that failed (NULL when none were scored)."""
    return case(
        (CallAudit.hrd_total > 0, CallAudit.hrd_failed * 100.0 / CallAudit.hrd_total),
        else_=None,
    )


def _order(sort: str, descending: bool) -> list[Any]:
    key: Any
    if sort == "score":
        key = CallAudit.score_pct
    elif sort == "hrd":
        key = _hrd_rate()
    elif sort == "agent":
        key = func.lower(Agent.name)
    elif sort == "filename":
        key = func.lower(Call.original_filename)
    else:
        key = Call.created_at
    primary = key.desc().nulls_last() if descending else key.asc().nulls_last()
    # Stable tie-breaks so paging never shuffles rows that share a score.
    return [primary, Call.created_at.desc(), Call.id]


def _rows_query(f: AuditFilter) -> Any:
    # Typed Any on purpose: how a multi-column Select is spelled differs between the mypy /
    # SQLAlchemy-stubs versions used locally and in CI, and nothing downstream relies on it.
    return (
        select(CallAudit, Call, Agent.name, Report.id, Scorecard.name, Scorecard.version)
        .join(Call, Call.id == CallAudit.call_id)
        .join(Agent, Agent.id == Call.agent_id, isouter=True)
        .join(Report, Report.call_id == Call.id, isouter=True)
        .join(Scorecard, Scorecard.id == CallAudit.scorecard_id, isouter=True)
        .where(*_conditions(f))
    )


def row_to_dict(
    audit: CallAudit,
    call: Call,
    agent_name: str | None,
    report_id: uuid.UUID | None,
    scorecard_name: str | None = None,
    scorecard_version: int | None = None,
) -> dict[str, Any]:
    passed = None if audit.score_pct is None else audit.score_pct >= audit.pass_threshold
    hrd_pct = (
        round(audit.hrd_failed * 100.0 / audit.hrd_total, 1) if audit.hrd_total > 0 else None
    )
    feedback = audit.feedback or {}
    return {
        "call_id": call.id,
        "agent_id": call.agent_id,
        "agent_name": agent_name,
        "original_filename": call.original_filename,
        "uploaded_at": call.created_at,
        "audited_at": audit.created_at,
        "duration_sec": call.duration_sec,
        "option": call.option,
        "report_id": report_id,
        "media_purged": call.media_purged_at is not None,
        "scorecard_name": scorecard_name,
        "scorecard_version": scorecard_version,
        "score_pct": audit.score_pct,
        "passed": passed,
        "pass_threshold": audit.pass_threshold,
        "points_awarded": audit.points_awarded,
        "points_possible": audit.points_possible,
        "hrd_total": audit.hrd_total,
        "hrd_failed": audit.hrd_failed,
        "hrd_fail_pct": hrd_pct,
        "call_outcome": audit.call_outcome,
        "executive_summary": audit.executive_summary,
        "objection_count": len(feedback.get("objections") or []),
        "call_type": audit.call_type,
        "needs_review": audit.needs_review,
    }


async def list_rows(
    session: AsyncSession,
    f: AuditFilter,
    *,
    sort: str = "date",
    descending: bool = True,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    total = await session.scalar(
        select(func.count())
        .select_from(CallAudit)
        .join(Call, Call.id == CallAudit.call_id)
        .where(*_conditions(f))
    )
    rows = (
        await session.execute(
            _rows_query(f).order_by(*_order(sort, descending)).limit(limit).offset(offset)
        )
    ).all()
    return [row_to_dict(*row) for row in rows], int(total or 0)


def _kpi_columns() -> list[Any]:
    scored = CallAudit.score_pct.isnot(None)
    return [
        func.count().label("calls"),
        func.count().filter(scored).label("scored"),
        func.avg(CallAudit.score_pct).label("avg_score"),
        func.count().filter(CallAudit.score_pct >= CallAudit.pass_threshold).label("passed"),
        func.count().filter(CallAudit.hrd_failed > 0).label("hrd_failed_calls"),
        func.coalesce(func.sum(CallAudit.hrd_failed), 0).label("hrd_failed_items"),
        func.coalesce(func.sum(CallAudit.hrd_total), 0).label("hrd_total_items"),
    ]


def _kpis(row: Any) -> dict[str, Any]:
    calls = int(row.calls or 0)
    scored = int(row.scored or 0)
    passed = int(row.passed or 0)
    hrd_failed_items = int(row.hrd_failed_items or 0)
    hrd_total_items = int(row.hrd_total_items or 0)
    return {
        "calls": calls,
        "scored": scored,
        "avg_score": round(float(row.avg_score), 1) if row.avg_score is not None else None,
        "passed": passed,
        "pass_rate": round(passed * 100.0 / scored, 1) if scored else None,
        "hrd_failed_calls": int(row.hrd_failed_calls or 0),
        "hrd_failed_items": hrd_failed_items,
        "hrd_total_items": hrd_total_items,
        # Pooled across calls: of every HRD check that applied, the share that failed.
        "hrd_fail_pct": (
            round(hrd_failed_items * 100.0 / hrd_total_items, 1) if hrd_total_items else None
        ),
    }


async def stats(session: AsyncSession, f: AuditFilter) -> dict[str, Any]:
    """KPI tiles + per-agent breakdown + daily trend for the filtered set."""
    base = (
        select(*_kpi_columns())
        .select_from(CallAudit)
        .join(Call, Call.id == CallAudit.call_id)
        .where(*_conditions(f))
    )
    overall = _kpis((await session.execute(base)).one())

    agent_rows = (
        await session.execute(
            select(Call.agent_id, Agent.name, *_kpi_columns())
            .select_from(CallAudit)
            .join(Call, Call.id == CallAudit.call_id)
            .join(Agent, Agent.id == Call.agent_id, isouter=True)
            .where(*_conditions(f))
            .group_by(Call.agent_id, Agent.name)
            .order_by(func.avg(CallAudit.score_pct).asc().nulls_last())
        )
    ).all()
    agents = [
        {"agent_id": r.agent_id, "agent_name": r.name, **_kpis(r)} for r in agent_rows
    ]

    day = func.date_trunc("day", Call.created_at).label("day")
    trend_rows = (
        await session.execute(
            select(day, *_kpi_columns())
            .select_from(CallAudit)
            .join(Call, Call.id == CallAudit.call_id)
            .where(*_conditions(f))
            .group_by(day)
            .order_by(day)
        )
    ).all()
    trend = [{"day": r.day, **_kpis(r)} for r in trend_rows]
    return {**overall, "agents": agents, "trend": trend}


async def missed_items(
    session: AsyncSession, f: AuditFilter, *, limit: int = 10
) -> list[dict[str, Any]]:
    """Scorecard items agents lose marks on (NO or PARTIAL): high-risk items first, then
    by how often they are missed when they apply.

    Grouped by item wording rather than id, so a scorecard that was edited (a new version,
    new item ids) still counts as one line.
    """
    misses = func.count().filter(CallAuditItem.outcome.in_(("NO", "PARTIAL")))
    # Times the item was actually judged. Monitor-only items are judged too (that is
    # the point of monitoring them), so this is by outcome, not by points.
    scored_n = func.count().filter(CallAuditItem.outcome.in_(_JUDGED))
    rate = misses * 1.0 / func.nullif(scored_n, 0)
    scored_calls = await _scored_calls(session, f)
    rows = (
        await session.execute(
            select(
                ScorecardItem.text,
                ScorecardItem.severity,
                func.count().filter(CallAuditItem.outcome == "NO").label("no"),
                func.count().filter(CallAuditItem.outcome == "PARTIAL").label("partial"),
                func.count().filter(CallAuditItem.outcome.in_(_JUDGED)).label("scored"),
                func.bool_and(ScorecardItem.scored.is_(False)).label("monitor_only"),
                func.max(ScorecardItem.weight).label("weight"),
                _lost_pct().label("lost_pct"),
            )
            .select_from(CallAuditItem)
            .join(CallAudit, CallAudit.id == CallAuditItem.audit_id)
            .join(Call, Call.id == CallAudit.call_id)
            .join(ScorecardItem, ScorecardItem.id == CallAuditItem.scorecard_item_id)
            .where(*_conditions(f), ScorecardItem.kind != METRIC)
            .group_by(ScorecardItem.text, ScorecardItem.severity)
            .having(misses > 0)
            .order_by(
                case((ScorecardItem.severity == "HRD", 0), else_=1),
                rate.desc().nulls_last(),
                misses.desc(),
                ScorecardItem.text,
            )
            .limit(limit)
        )
    ).all()
    out = []
    for r in rows:
        scored = int(r.scored or 0)
        missed = int(r.no or 0) + int(r.partial or 0)
        out.append(
            {
                "text": r.text,
                "severity": r.severity,
                "monitor_only": bool(r.monitor_only),
                "no": int(r.no or 0),
                "partial": int(r.partial or 0),
                "scored": scored,
                "miss_rate": round(missed * 100.0 / scored, 1) if scored else None,
                "weight": float(r.weight or 0),
                "score_gain": _gain(r.lost_pct, scored_calls),
            }
        )
    return out


def _lost_pct() -> ColumnElement[Any]:
    """Summed over calls: the score (in percentage points) each call lost on the item."""
    return func.sum(
        (CallAuditItem.possible - CallAuditItem.awarded)
        * 100.0
        / func.nullif(CallAudit.points_possible, 0)
    )


def _gain(lost_pct: Any, scored_calls: int) -> float | None:
    """How far the average score would rise if the item had been met on every call."""
    if not scored_calls:
        return None
    return round(float(lost_pct or 0) / scored_calls, 1)


async def _scored_calls(session: AsyncSession, f: AuditFilter) -> int:
    total = await session.scalar(
        select(func.count())
        .select_from(CallAudit)
        .join(Call, Call.id == CallAudit.call_id)
        .where(*_conditions(f), CallAudit.score_pct.isnot(None))
    )
    return int(total or 0)


async def missed_items_by_agent(
    session: AsyncSession, f: AuditFilter, *, per_agent: int = 4
) -> dict[str, list[dict[str, Any]]]:
    """For each agent, the items they lose marks on most often (exact counts)."""
    misses = func.count().filter(CallAuditItem.outcome.in_(("NO", "PARTIAL")))
    scored_rows = (
        await session.execute(
            select(Agent.name, func.count())
            .select_from(CallAudit)
            .join(Call, Call.id == CallAudit.call_id)
            .join(Agent, Agent.id == Call.agent_id, isouter=True)
            .where(*_conditions(f), CallAudit.score_pct.isnot(None))
            .group_by(Agent.name)
        )
    ).all()
    scored_by_agent = {name or "Unknown": int(n) for name, n in scored_rows}
    rows = (
        await session.execute(
            select(
                Agent.name,
                ScorecardItem.text,
                ScorecardItem.severity,
                func.count().filter(CallAuditItem.outcome == "NO").label("no"),
                func.count().filter(CallAuditItem.outcome == "PARTIAL").label("partial"),
                func.count().filter(CallAuditItem.outcome.in_(_JUDGED)).label("scored"),
                _lost_pct().label("lost_pct"),
            )
            .select_from(CallAuditItem)
            .join(CallAudit, CallAudit.id == CallAuditItem.audit_id)
            .join(Call, Call.id == CallAudit.call_id)
            .join(Agent, Agent.id == Call.agent_id, isouter=True)
            .join(ScorecardItem, ScorecardItem.id == CallAuditItem.scorecard_item_id)
            .where(*_conditions(f), ScorecardItem.kind != METRIC)
            .group_by(Agent.name, ScorecardItem.text, ScorecardItem.severity)
            .having(misses > 0)
            .order_by(Agent.name, misses.desc(), ScorecardItem.text)
        )
    ).all()
    out: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        bucket = out.setdefault(r.name or "Unknown", [])
        if len(bucket) < per_agent:
            bucket.append(
                {
                    "text": r.text,
                    "severity": r.severity,
                    "no": int(r.no or 0),
                    "partial": int(r.partial or 0),
                    "scored": int(r.scored or 0),
                    "score_gain": _gain(
                        r.lost_pct, scored_by_agent.get(r.name or "Unknown", 0)
                    ),
                }
            )
    return out


async def pass_marks(session: AsyncSession, f: AuditFilter) -> list[tuple[int, int]]:
    """Each pass mark that applied to the calls in scope, with how many calls it applied to.
    Usually one; more when the scorecard's pass mark was changed between versions."""
    rows = (
        await session.execute(
            select(CallAudit.pass_threshold, func.count())
            .select_from(CallAudit)
            .join(Call, Call.id == CallAudit.call_id)
            .where(*_conditions(f))
            .group_by(CallAudit.pass_threshold)
            .order_by(func.count().desc(), CallAudit.pass_threshold)
        )
    ).all()
    return [(int(mark), int(n)) for mark, n in rows]


TREND_WINDOWS = (7, 14, 30)  # "the last N days against the N days before"
TREND_WEEKS = 12


async def _window(
    session: AsyncSession, f: AuditFilter, start: datetime, end: datetime
) -> dict[str, Any]:
    row = (
        await session.execute(
            select(*_kpi_columns())
            .select_from(CallAudit)
            .join(Call, Call.id == CallAudit.call_id)
            .where(*_conditions(f), Call.created_at >= start, Call.created_at < end)
        )
    ).one()
    return _kpis(row)


async def trend(
    session: AsyncSession, f: AuditFilter, *, now: datetime | None = None
) -> dict[str, Any]:
    """How the figures moved over time, for the calls in scope.

    ``periods``: the last N days against the N days before them, for each N whose two
    windows lie wholly inside the scope (a comparison that the filter cuts short would
    mislead). ``weeks``: one KPI row per calendar week (Monday start, UTC), oldest first.
    """
    current = now or datetime.now(UTC)
    to_now = f.date_to is None or f.date_to >= current
    end = current if to_now or f.date_to is None else f.date_to

    periods: list[dict[str, Any]] = []
    for days in TREND_WINDOWS:
        middle = end - timedelta(days=days)
        start = end - timedelta(days=2 * days)
        if f.date_from is not None and start < f.date_from:
            continue
        recent = await _window(session, f, middle, end)
        before = await _window(session, f, start, middle)
        if recent["calls"] or before["calls"]:
            periods.append({"days": days, "recent": recent, "before": before})

    week = func.date_trunc("week", func.timezone("UTC", Call.created_at)).label("week")
    week_rows = (
        await session.execute(
            select(week, *_kpi_columns())
            .select_from(CallAudit)
            .join(Call, Call.id == CallAudit.call_id)
            .where(*_conditions(f))
            .group_by(week)
            .order_by(week.desc())
            .limit(TREND_WEEKS)
        )
    ).all()
    weeks = [{"week": r.week, **_kpis(r)} for r in reversed(week_rows)]
    return {"end": end, "to_now": to_now, "periods": periods, "weeks": weeks}


async def audits_for_digest(
    session: AsyncSession, f: AuditFilter, *, limit: int
) -> tuple[list[tuple[CallAudit, Call, str | None]], int]:
    """The most recent audits in scope (+ how many matched in total), for aggregation."""
    total = await session.scalar(
        select(func.count())
        .select_from(CallAudit)
        .join(Call, Call.id == CallAudit.call_id)
        .where(*_conditions(f))
    )
    rows = (
        await session.execute(
            select(CallAudit, Call, Agent.name)
            .join(Call, Call.id == CallAudit.call_id)
            .join(Agent, Agent.id == Call.agent_id, isouter=True)
            .where(*_conditions(f))
            .order_by(Call.created_at.desc())
            .limit(limit)
        )
    ).all()
    return [(r[0], r[1], r[2]) for r in rows], int(total or 0)


async def missed_by_audit(
    session: AsyncSession, audit_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[tuple[str, str, str]]]:
    """For each audit: its (outcome, severity, item text) rows where marks were lost."""
    if not audit_ids:
        return {}
    rows = (
        await session.execute(
            select(
                CallAuditItem.audit_id,
                CallAuditItem.outcome,
                ScorecardItem.severity,
                ScorecardItem.text,
            )
            .join(ScorecardItem, ScorecardItem.id == CallAuditItem.scorecard_item_id)
            .where(
                CallAuditItem.audit_id.in_(audit_ids),
                CallAuditItem.outcome.in_(("NO", "PARTIAL")),
                ScorecardItem.kind != METRIC,
            )
            .order_by(ScorecardItem.sort_order)
        )
    ).all()
    out: dict[uuid.UUID, list[tuple[str, str, str]]] = {}
    for audit_id, outcome, severity, text in rows:
        out.setdefault(audit_id, []).append((outcome, severity, text))
    return out


# ── call types ──────────────────────────────────────────────────────────────────────────
async def call_type_rows(
    session: AsyncSession, f: AuditFilter
) -> list[tuple[str | None, str | None, int]]:
    """(agent name, call type, calls) for the calls in scope, ignoring the call-type filter."""
    whole = replace(f, call_type=None)
    rows = (
        await session.execute(
            select(Agent.name, CallAudit.call_type, func.count())
            .select_from(CallAudit)
            .join(Call, Call.id == CallAudit.call_id)
            .join(Agent, Agent.id == Call.agent_id, isouter=True)
            .where(*_conditions(whole))
            .group_by(Agent.name, CallAudit.call_type)
        )
    ).all()
    return [(agent, call_type, int(n)) for agent, call_type, n in rows]


async def call_type_breakdown(
    session: AsyncSession,
    f: AuditFilter,
    rows: list[tuple[str | None, str | None, int]] | None = None,
) -> list[dict[str, Any]]:
    """How many calls in scope fell into each call type.

    The process's current types come first, in their order and even at zero, so the split
    always reads the same way. Then any type that only older calls carry (renamed or
    deleted since), then the calls that fitted no type."""
    counts: Counter[str | None] = Counter()
    for _agent, call_type, n in rows if rows is not None else await call_type_rows(session, f):
        counts[call_type] += n
    configured = effective_call_types(await get_in_use(session, f.portfolio_id))
    out: list[dict[str, Any]] = [
        {
            "name": c["name"],
            "description": c["description"],
            "count": counts.pop(c["name"], 0),
            "configured": True,
        }
        for c in configured
    ]
    unclassified = counts.pop(None, 0)
    others = sorted(
        ((name, n) for name, n in counts.items() if name is not None),
        key=lambda kv: (-kv[1], kv[0]),
    )
    out += [
        {"name": name, "description": None, "count": n, "configured": False}
        for name, n in others
    ]
    if unclassified:
        out.append(
            {"name": None, "description": None, "count": unclassified, "configured": False}
        )
    return out


# ── tracked metrics ─────────────────────────────────────────────────────────────────────
NOT_STATED = "Not stated"


def _metric_rows(stmt: Any, f: AuditFilter) -> Any:
    """``stmt`` over the tracked-metric results of the calls in scope."""
    return (
        stmt.select_from(CallAuditItem)
        .join(ScorecardItem, ScorecardItem.id == CallAuditItem.scorecard_item_id)
        .join(CallAudit, CallAudit.id == CallAuditItem.audit_id)
        .join(Call, Call.id == CallAudit.call_id)
        .join(Agent, Agent.id == Call.agent_id, isouter=True)
        .where(*_conditions(f), ScorecardItem.kind == METRIC)
    )


def _rate(achieved: int, applied: int) -> float | None:
    return round(achieved * 100.0 / applied, 1) if applied else None


async def metric_stats(
    session: AsyncSession, f: AuditFilter, *, examples: int = 3, agent_reasons: int = 3
) -> list[dict[str, Any]]:
    """Each tracked metric across the calls in scope.

    For every metric: how often it was achieved on the calls it applied to, the reasons it
    was not (most frequent first, each with the most recent calls it happened on), and the
    same rate per agent with that agent's main reasons. Grouped by the metric's name, so a
    metric keeps its history when the scorecard around it is edited.
    """
    reason = func.coalesce(CallAuditItem.reason_category, NOT_STATED)
    totals = (
        await session.execute(
            _metric_rows(
                select(
                    ScorecardItem.text,
                    CallAuditItem.outcome,
                    reason.label("reason"),
                    func.count().label("n"),
                    func.min(ScorecardItem.sort_order).label("pos"),
                    func.max(ScorecardItem.guidance).label("guidance"),
                ),
                f,
            ).group_by(ScorecardItem.text, CallAuditItem.outcome, reason)
        )
    ).all()
    if not totals:
        return []
    per_agent = (
        await session.execute(
            _metric_rows(
                select(
                    ScorecardItem.text,
                    Agent.name,
                    CallAuditItem.outcome,
                    reason.label("reason"),
                    func.count().label("n"),
                ),
                f,
            ).group_by(ScorecardItem.text, Agent.name, CallAuditItem.outcome, reason)
        )
    ).all()
    rank = (
        func.row_number()
        .over(partition_by=(ScorecardItem.text, reason), order_by=Call.created_at.desc())
        .label("rank")
    )
    latest = _metric_rows(
        select(
            ScorecardItem.text.label("text"),
            reason.label("reason"),
            Call.id.label("call_id"),
            Call.original_filename.label("original_filename"),
            Agent.name.label("agent_name"),
            Call.created_at.label("uploaded_at"),
            CallAuditItem.reason.label("detail"),
            rank,
        ),
        f,
    ).where(CallAuditItem.outcome == "NO").subquery()
    example_rows = (
        await session.execute(
            select(latest).where(latest.c.rank <= examples).order_by(latest.c.uploaded_at.desc())
        )
    ).all()
    examples_by: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in example_rows:
        examples_by.setdefault((row.text, row.reason), []).append(
            {
                "call_id": row.call_id,
                "original_filename": row.original_filename,
                "agent_name": row.agent_name,
                "uploaded_at": row.uploaded_at,
                "detail": row.detail or "",
            }
        )

    metrics: dict[str, dict[str, Any]] = {}
    for row in totals:
        metric = metrics.setdefault(
            row.text,
            {"text": row.text, "guidance": None, "pos": row.pos, "achieved": 0, "missed": 0,
             "not_applicable": 0, "reasons": Counter(), "agents": {}},
        )
        metric["pos"] = min(metric["pos"], row.pos)
        metric["guidance"] = metric["guidance"] or row.guidance
        count = int(row.n)
        if row.outcome == "YES":
            metric["achieved"] += count
        elif row.outcome == "NO":
            metric["missed"] += count
            metric["reasons"][row.reason] += count
        else:  # NA, or the AI gave no usable answer: the metric did not apply
            metric["not_applicable"] += count
    for row in per_agent:
        agent = metrics[row.text]["agents"].setdefault(
            row.name or "Unknown", {"achieved": 0, "missed": 0, "reasons": Counter()}
        )
        count = int(row.n)
        if row.outcome == "YES":
            agent["achieved"] += count
        elif row.outcome == "NO":
            agent["missed"] += count
            agent["reasons"][row.reason] += count

    def ranked(counter: Counter[str]) -> list[tuple[str, int]]:
        return sorted(counter.items(), key=lambda kv: (-kv[1], kv[0]))

    out: list[dict[str, Any]] = []
    for metric in sorted(metrics.values(), key=lambda m: (m["pos"], m["text"])):
        applied = metric["achieved"] + metric["missed"]
        agents = [
            {
                "agent_name": name,
                "applied": a["achieved"] + a["missed"],
                "achieved": a["achieved"],
                "rate": _rate(a["achieved"], a["achieved"] + a["missed"]),
                "reasons": [
                    {"reason": label, "count": n}
                    for label, n in ranked(a["reasons"])[:agent_reasons]
                ],
            }
            for name, a in metric["agents"].items()
            if a["achieved"] + a["missed"] > 0
        ]
        agents.sort(key=lambda a: (a["rate"], a["agent_name"]))  # lowest rate first
        out.append(
            {
                "text": metric["text"],
                "guidance": metric["guidance"],
                "applied": applied,
                "achieved": metric["achieved"],
                "missed": metric["missed"],
                "not_applicable": metric["not_applicable"],
                "rate": _rate(metric["achieved"], applied),
                "reasons": [
                    {
                        "reason": label,
                        "count": n,
                        "examples": examples_by.get((metric["text"], label), []),
                    }
                    for label, n in ranked(metric["reasons"])
                ],
                "agents": agents,
            }
        )
    return out


async def metrics_by_audit(
    session: AsyncSession, audit_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[tuple[str, str, str | None, str | None]]]:
    """For each audit: its tracked metrics as (name, outcome, reason category, detail)."""
    if not audit_ids:
        return {}
    rows = (
        await session.execute(
            select(
                CallAuditItem.audit_id,
                ScorecardItem.text,
                CallAuditItem.outcome,
                CallAuditItem.reason_category,
                CallAuditItem.reason,
            )
            .join(ScorecardItem, ScorecardItem.id == CallAuditItem.scorecard_item_id)
            .where(CallAuditItem.audit_id.in_(audit_ids), ScorecardItem.kind == METRIC)
            .order_by(ScorecardItem.sort_order)
        )
    ).all()
    out: dict[uuid.UUID, list[tuple[str, str, str | None, str | None]]] = {}
    for audit_id, text, outcome, category, detail in rows:
        out.setdefault(audit_id, []).append((text, outcome, category, detail))
    return out


async def audit_detail(
    session: AsyncSession, portfolio_id: uuid.UUID, call_id: uuid.UUID
) -> dict[str, Any] | None:
    """One call's short audit: header numbers, the coaching note and every scorecard line."""
    row = (
        await session.execute(
            _rows_query(AuditFilter(portfolio_id=portfolio_id)).where(Call.id == call_id)
        )
    ).first()
    if row is None:
        return None
    audit: CallAudit = row[0]
    base = row_to_dict(*row)
    item_rows = (
        await session.execute(
            select(CallAuditItem, ScorecardItem)
            .join(ScorecardItem, ScorecardItem.id == CallAuditItem.scorecard_item_id)
            .where(CallAuditItem.audit_id == audit.id)
            .order_by(ScorecardItem.sort_order, ScorecardItem.id)
        )
    ).all()
    items = [
        {
            "id": ai.id,
            "text": si.text,
            "weight": si.weight,
            "severity": si.severity,
            "scoring": si.scoring,
            "auditable": si.auditable,
            "scored": si.scored,
            "outcome": ai.outcome,
            "awarded": ai.awarded,
            "possible": ai.possible,
            "evidence_quote": ai.evidence_quote,
            "evidence_offset_sec": ai.evidence_offset_sec,
            "evidence_end_sec": ai.evidence_end_sec,
            "quote_verified": ai.quote_verified,
            "reason": ai.reason,
            "needs_review": ai.needs_review,
            "review_reason": ai.review_reason,
        }
        for ai, si in item_rows
        if si.kind != METRIC
    ]
    metrics = [
        {
            "id": ai.id,
            "text": si.text,
            "outcome": ai.outcome,
            "reason_category": ai.reason_category,
            "reason": ai.reason,
            "evidence_quote": ai.evidence_quote,
            "evidence_offset_sec": ai.evidence_offset_sec,
            "evidence_end_sec": ai.evidence_end_sec,
            "quote_verified": ai.quote_verified,
        }
        for ai, si in item_rows
        if si.kind == METRIC
    ]
    feedback = audit.feedback or {}
    return {
        **base,
        "call_type_reason": str(feedback.get("call_type_reason") or "") or None,
        "did_well": list(feedback.get("did_well") or []),
        "improve": list(feedback.get("improve") or []),
        "objections": list(feedback.get("objections") or []),
        "items": items,
        "metrics": metrics,
    }
