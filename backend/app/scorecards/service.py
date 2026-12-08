"""Scorecard builder service: CRUD, versioning and the one-in-use-per-portfolio rule.

Versioning mirrors checklists (and for a stronger reason — these scores feed incentives): a
scorecard version is **immutable once it has scored a call**. Editing an unused scorecard
changes it in place; editing one a stored audit points at publishes a new version (same
``family_id``, ``version`` + 1) and archives the old, so every historical score still resolves
to the exact items and weights it was computed from.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import CallAudit, Scorecard, ScorecardItem
from app.scorecards.scoring import SCORING_TYPES, SEVERITIES
from app.scorecards.templates import DEFAULT_CALL_TYPES

METRIC = "METRIC"  # ScorecardItem.kind for a tracked metric; anything else is a line item


def _brief(value: str | None) -> str | None:
    text = (value or "").strip()
    return text or None


def _add_items(session: AsyncSession, scorecard_id: uuid.UUID, items: list[dict[str, Any]]) -> None:
    """Persist items. Position in ``items`` is the display order (never a client-sent index)."""
    for i, item in enumerate(items):
        # Not marked (or not recognised) means low risk: an item is only HRD / MRD when
        # somebody deliberately said so.
        severity = str(item.get("severity") or "LRD").upper()
        scoring = str(item.get("scoring") or "OBJECTIVE").upper()
        session.add(
            ScorecardItem(
                scorecard_id=scorecard_id,
                sort_order=i,
                text=str(item["text"]).strip(),
                weight=float(item.get("weight", 5)),
                severity=severity if severity in SEVERITIES else "LRD",
                scoring=scoring if scoring in SCORING_TYPES else "OBJECTIVE",
                auditable=bool(item.get("auditable", True)),
                scored=bool(item.get("scored", True)),
                guidance=(str(item["guidance"]).strip() or None) if item.get("guidance") else None,
            )
        )


def _add_metrics(
    session: AsyncSession, scorecard_id: uuid.UUID, metrics: list[dict[str, Any]], *, after: int
) -> None:
    """Persist the tracked metrics. They live in the items table (same versioning, same
    re-apply, same storage per call) but are never scored: ``scored`` is False and the
    weight is zero, so no arithmetic can pick them up by accident."""
    for i, metric in enumerate(metrics):
        reasons = [str(r).strip() for r in (metric.get("reasons") or []) if str(r).strip()]
        session.add(
            ScorecardItem(
                scorecard_id=scorecard_id,
                sort_order=after + i,
                text=str(metric["text"]).strip(),
                weight=0.0,
                severity="LRD",
                scoring="OBJECTIVE",
                auditable=True,
                scored=False,
                guidance=(str(metric["guidance"]).strip() or None)
                if metric.get("guidance")
                else None,
                kind=METRIC,
                reasons=reasons,
            )
        )


def effective_call_types(scorecard: Scorecard | None) -> list[dict[str, str]]:
    """The call types a scorecard sorts calls into, in display order.

    NULL (a scorecard saved before call types existed) means the default list, so every
    process has call types until somebody changes them. An empty list means none."""
    if scorecard is None:
        return []
    raw = scorecard.call_types if scorecard.call_types is not None else DEFAULT_CALL_TYPES
    return _clean_call_types([dict(c) for c in raw])


def _clean_call_types(raw: list[dict[str, Any]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in raw:
        name = " ".join(str(entry.get("name") or "").split())[:60]
        if not name or name.casefold() in seen:
            continue
        seen.add(name.casefold())
        description = " ".join(str(entry.get("description") or "").split())[:600]
        out.append({"name": name, "description": description})
    return out


def only_items(rows: list[ScorecardItem]) -> list[ScorecardItem]:
    """The scorecard lines, without the tracked metrics."""
    return [r for r in rows if r.kind != METRIC]


def only_metrics(rows: list[ScorecardItem]) -> list[ScorecardItem]:
    return [r for r in rows if r.kind == METRIC]


async def list_scorecards(session: AsyncSession, portfolio_id: uuid.UUID) -> list[Scorecard]:
    rows = await session.scalars(
        select(Scorecard)
        .where(Scorecard.portfolio_id == portfolio_id, Scorecard.status == "active")
        .order_by(Scorecard.created_at)
    )
    return list(rows)


async def get_scorecard(
    session: AsyncSession, portfolio_id: uuid.UUID, scorecard_id: uuid.UUID
) -> Scorecard | None:
    result: Scorecard | None = await session.scalar(
        select(Scorecard).where(
            Scorecard.id == scorecard_id, Scorecard.portfolio_id == portfolio_id
        )
    )
    return result


async def get_items(session: AsyncSession, scorecard_id: uuid.UUID) -> list[ScorecardItem]:
    rows = await session.scalars(
        select(ScorecardItem)
        .where(ScorecardItem.scorecard_id == scorecard_id)
        .order_by(ScorecardItem.sort_order, ScorecardItem.id)
    )
    return list(rows)


async def get_in_use(session: AsyncSession, portfolio_id: uuid.UUID) -> Scorecard | None:
    """The scorecard new calls in this portfolio are scored against (None = scoring is off)."""
    result: Scorecard | None = await session.scalar(
        select(Scorecard).where(
            Scorecard.portfolio_id == portfolio_id,
            Scorecard.in_use.is_(True),
            Scorecard.status == "active",
        )
    )
    return result


async def is_used(session: AsyncSession, scorecard_id: uuid.UUID) -> bool:
    found = await session.scalar(
        select(CallAudit.id).where(CallAudit.scorecard_id == scorecard_id).limit(1)
    )
    return found is not None


async def _clear_in_use(session: AsyncSession, portfolio_id: uuid.UUID) -> None:
    await session.execute(
        update(Scorecard)
        .where(Scorecard.portfolio_id == portfolio_id, Scorecard.in_use.is_(True))
        .values(in_use=False)
    )
    await session.flush()


async def create_scorecard(
    session: AsyncSession,
    portfolio_id: uuid.UUID,
    *,
    name: str,
    items: list[dict[str, Any]],
    pass_threshold: int = 70,
    in_use: bool | None = None,
    process_brief: str | None = None,
    metrics: list[dict[str, Any]] | None = None,
    call_types: list[dict[str, Any]] | None = None,
) -> Scorecard:
    """Create a scorecard. The portfolio's FIRST scorecard goes into use automatically —
    a scorecard nobody switched on would silently score nothing."""
    if in_use is None:
        in_use = await get_in_use(session, portfolio_id) is None
    if in_use:
        await _clear_in_use(session, portfolio_id)
    scorecard = Scorecard(
        portfolio_id=portfolio_id,
        family_id=uuid.uuid4(),
        name=name,
        version=1,
        status="active",
        in_use=in_use,
        pass_threshold=pass_threshold,
        process_brief=_brief(process_brief),
        call_types=_clean_call_types(
            call_types if call_types is not None else [dict(c) for c in DEFAULT_CALL_TYPES]
        ),
    )
    session.add(scorecard)
    await session.flush()
    _add_items(session, scorecard.id, items)
    _add_metrics(session, scorecard.id, metrics or [], after=len(items))
    await session.flush()
    return scorecard


async def update_scorecard(
    session: AsyncSession,
    scorecard: Scorecard,
    *,
    name: str,
    items: list[dict[str, Any]],
    pass_threshold: int,
    process_brief: str | None = None,
    metrics: list[dict[str, Any]] | None = None,
    call_types: list[dict[str, Any]] | None = None,
) -> Scorecard:
    """Edit in place if no call was scored with it; otherwise publish a new version.
    ``call_types`` None keeps the scorecard's current call types."""
    new_types = (
        _clean_call_types(call_types)
        if call_types is not None
        else effective_call_types(scorecard)
    )
    if not await is_used(session, scorecard.id):
        scorecard.name = name
        scorecard.pass_threshold = pass_threshold
        scorecard.process_brief = _brief(process_brief)
        scorecard.call_types = new_types
        await session.execute(
            delete(ScorecardItem).where(ScorecardItem.scorecard_id == scorecard.id)
        )
        _add_items(session, scorecard.id, items)
        _add_metrics(session, scorecard.id, metrics or [], after=len(items))
        await session.flush()
        return scorecard

    was_in_use = scorecard.in_use
    scorecard.status = "archived"
    scorecard.in_use = False
    await session.flush()  # release the one-in-use slot before the new version takes it
    new_version = Scorecard(
        portfolio_id=scorecard.portfolio_id,
        family_id=scorecard.family_id,
        name=name,
        version=scorecard.version + 1,
        status="active",
        in_use=was_in_use,
        pass_threshold=pass_threshold,
        process_brief=_brief(process_brief),
        call_types=new_types,
    )
    session.add(new_version)
    await session.flush()
    _add_items(session, new_version.id, items)
    _add_metrics(session, new_version.id, metrics or [], after=len(items))
    await session.flush()
    return new_version


async def set_in_use(session: AsyncSession, scorecard: Scorecard, on: bool) -> Scorecard:
    """Switch scoring to this scorecard (or off). At most one is in use per portfolio."""
    if on:
        await _clear_in_use(session, scorecard.portfolio_id)
    scorecard.in_use = on
    await session.flush()
    return scorecard


async def soft_delete(session: AsyncSession, scorecard: Scorecard) -> None:
    """Hide the whole family but keep the rows: stored audits must keep resolving."""
    await session.execute(
        update(Scorecard)
        .where(Scorecard.family_id == scorecard.family_id)
        .values(status="deleted", in_use=False)
    )
    await session.flush()
