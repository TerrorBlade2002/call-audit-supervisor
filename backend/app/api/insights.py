"""Insights over a process's audited calls, and the "ask a question" box.

Aggregates are plain SQL / Python over stored audits. The question box sends the audits in
scope to the model as a text digest and returns its answer; nothing is stored.
"""

from __future__ import annotations

import uuid
from collections import Counter
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.audits import build_filter, scope_label
from app.authz import AuthContext, authorize
from app.config import settings
from app.costs.usage import collect_usage, store_usage
from app.db import get_session
from app.judge import provider
from app.judge.prompt_store import load_active_prompts
from app.processing import get_processing_settings
from app.rbac import Action
from app.scorecards import insights, queries
from app.scorecards.schemas import (
    AskIn,
    AskOut,
    AuditStatsOut,
    ImproveOut,
    InsightsOut,
    MetricStatOut,
    MissedItemOut,
    ObjectionStatOut,
    OutcomeStatOut,
)

router = APIRouter(tags=["insights"])

# How many of the most recent audits feed the objection / coaching panels.
PANEL_MAX_CALLS = 1000

# Set to replace the AI (tests); otherwise each question uses the AI provider in effect.
_answerer: insights.InsightAnswerer | None = None
# One answerer per Gemini client, so its cap on concurrent questions holds.
_by_client: dict[int, insights.GeminiAnswerer] = {}


async def get_answerer() -> insights.InsightAnswerer:
    """The answerer on the AI provider in effect (Admin → AI provider); stub without one."""
    if _answerer is not None:
        return _answerer
    client = await provider.current_client(settings)
    if client is None:
        return insights.StubAnswerer()
    answerer = _by_client.get(id(client))
    if answerer is None:
        answerer = _by_client[id(client)] = insights.GeminiAnswerer(
            client=client, model=settings.gemini_model_primary, retry=settings.ratelimit
        )
    return answerer


@router.get("/portfolios/{pid}/insights", response_model=InsightsOut)
async def get_insights(
    pid: uuid.UUID,
    _ctx: Annotated[AuthContext, Depends(authorize(Action.INSIGHTS_VIEW))],
    session: Annotated[AsyncSession, Depends(get_session)],
    days: Annotated[int | None, Query(ge=1, le=3650)] = None,
    date_from: str | None = None,
    date_to: str | None = None,
    tz_offset: int = 0,
    agent_id: uuid.UUID | None = None,
) -> InsightsOut:
    """Where marks are being lost, which objections are not being handled, and by whom."""
    f = build_filter(
        pid, days=days, date_from=date_from, date_to=date_to, tz_offset=tz_offset,
        agent_id=agent_id,
    )
    stats = await queries.stats(session, f)
    missed = await queries.missed_items(session, f)
    rows, total = await queries.audits_for_digest(session, f, limit=PANEL_MAX_CALLS)
    audits = [row[0] for row in rows]
    return InsightsOut(
        stats=AuditStatsOut(**stats),
        metrics=[MetricStatOut(**m) for m in await queries.metric_stats(session, f)],
        missed_items=[MissedItemOut(**m) for m in missed],
        objections=[ObjectionStatOut(**o) for o in insights.objection_stats(audits)],
        coaching=[ImproveOut(**c) for c in insights.coaching_points(audits)],
        outcomes=[OutcomeStatOut(**o) for o in insights.outcome_stats(audits)],
        calls_considered=len(audits),
        calls_total=total,
    )


@router.post("/portfolios/{pid}/insights/ask", response_model=AskOut)
async def ask(
    pid: uuid.UUID,
    body: AskIn,
    _ctx: Annotated[AuthContext, Depends(authorize(Action.INSIGHTS_VIEW))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AskOut:
    """Answer a manager's question from the audited calls in scope (and nothing else)."""
    f = build_filter(
        pid, days=body.days, date_from=body.date_from, date_to=body.date_to,
        tz_offset=body.tz_offset, agent_id=body.agent_id,
    )
    rows, total = await queries.audits_for_digest(
        session, f, limit=insights.MAX_DIGEST_CALLS
    )
    scope = scope_label(days=body.days, date_from=body.date_from, date_to=body.date_to)
    if total > len(rows):
        scope += f"; the most recent {len(rows)} of {total} audited calls"
    if not rows:
        return AskOut(
            answer="There are no audited calls in this period yet, so there is nothing to "
            "analyse. Widen the date range, or upload calls with a QA scorecard switched on.",
            calls_considered=0, calls_total=0, scope=scope, ai=False,
        )
    type_rows = await queries.call_type_rows(session, f)
    by_agent_types: dict[str, Counter[str]] = {}
    for agent, call_type, n in type_rows:
        label = call_type or insights.NOT_CLASSIFIED_LABEL
        by_agent_types.setdefault(agent or "Unknown", Counter())[label] += n
    # Exact figures first (computed over EVERY call in scope, not just the ones listed), so
    # the model quotes numbers instead of counting call blocks, which it does unreliably.
    # The same goes for the pass mark, the trend over time, what each missed item costs the
    # average, and who did not handle each objection: asked about any of these without the
    # figure in hand, the model either declines or gets it wrong.
    facts = insights.build_facts(
        await queries.stats(session, f),
        await queries.missed_items(session, f, limit=15),
        await queries.missed_items_by_agent(session, f),
        insights.objection_stats([row[0] for row in rows]),
        pass_marks=await queries.pass_marks(session, f),
        trend=await queries.trend(session, f),
        objection_agents=insights.objection_agents(rows),
        metrics=await queries.metric_stats(session, f, examples=0),
        call_types=await queries.call_type_breakdown(session, f, type_rows),
        call_types_by_agent=by_agent_types,
    )
    audit_ids = [row[0].id for row in rows]
    lost = await queries.missed_by_audit(session, audit_ids)
    tracked = await queries.metrics_by_audit(session, audit_ids)
    calls = insights.build_digest(rows, lost, tracked)
    digest = f"{facts}\n\nCALLS (most recent first)\n\n{calls}"
    answerer = await get_answerer()
    system_prompt = (await load_active_prompts(session, pid)).get("insights")
    model = (await get_processing_settings(session, pid)).ai_model
    with collect_usage() as usage:
        try:
            answer = await answerer.answer(
                question=body.question.strip(),
                digest=digest,
                scope=scope,
                history=[turn.model_dump() for turn in body.history],
                # Admin-authored prompt for this box (Agent Studio): process first, then
                # global. None = the built-in prompt.
                system_prompt=system_prompt,
                model=model,
            )
        except Exception as exc:  # noqa: BLE001 — surface a clean message, not a stack trace
            answer = None
            failure: Exception | None = exc
        else:
            failure = None
    # Billed whether or not an answer came back.
    await store_usage(session, usage, portfolio_id=pid)
    await session.commit()
    if failure is not None or answer is None:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="The AI could not answer right now. Please try again in a moment.",
        ) from failure
    return AskOut(
        answer=answer.strip(),
        calls_considered=len(rows),
        calls_total=total,
        scope=scope,
        ai=not isinstance(answerer, insights.StubAnswerer),
    )
