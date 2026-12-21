"""Admin: AI cost dashboard (what transcription and Gemini cost, per call and in total).

Built from ``ai_usage`` (one row per billed request; see app.costs.usage). A call's audio
length is its transcription's duration, or, with no transcript, the length estimated from the
audio tokens the AI was billed for, so "per minute" means per minute of call audio processed.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Float, case, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import AuthContext, authorize_org
from app.costs.prices import PRICES_CHECKED
from app.costs.usage import ASSEMBLYAI, GEMINI
from app.db import get_session
from app.models import AiUsage, Call, Portfolio
from app.rbac import Action

router = APIRouter(tags=["admin"])

RECENT_CALLS = 50


def _f(value: Any) -> float:
    return float(value or 0)


def _ratio(num: float, den: float) -> float | None:
    return num / den if den else None


@router.get("/admin/ai-costs")
async def ai_costs(
    _ctx: Annotated[AuthContext, Depends(authorize_org(Action.USER_MANAGE))],
    session: Annotated[AsyncSession, Depends(get_session)],
    days: Annotated[int, Query(ge=0, le=3650)] = 30,
    portfolio_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Cost totals, averages per call and per audio minute, caching, and breakdowns by
    process, AI step and model, plus the most recent calls. ``days=0`` is all time."""
    conds = []
    since = None
    if days:
        since = datetime.now(UTC) - timedelta(days=days)
        conds.append(AiUsage.created_at >= since)
    if portfolio_id is not None:
        conds.append(AiUsage.portfolio_id == portfolio_id)

    cost = cast(AiUsage.cost_usd, Float)
    saved = cast(AiUsage.saved_usd, Float)
    is_stt = AiUsage.provider == ASSEMBLYAI
    is_gemini = AiUsage.provider == GEMINI

    # Per call: its cost split and audio length.
    per_call = (
        select(
            AiUsage.call_id.label("call_id"),
            AiUsage.portfolio_id.label("portfolio_id"),
            func.sum(cost).label("cost"),
            func.sum(case((is_stt, cost), else_=0.0)).label("stt_cost"),
            func.sum(case((is_gemini, cost), else_=0.0)).label("gemini_cost"),
            func.sum(saved).label("saved"),
            # The transcription's duration is exact; the AI's audio-token estimate is the
            # fallback for calls with no transcript.
            func.coalesce(
                func.max(case((is_stt, AiUsage.audio_seconds))), func.max(AiUsage.audio_seconds)
            ).label("audio_seconds"),
            func.sum(case((is_gemini, AiUsage.input_tokens), else_=0)).label("input_tokens"),
            func.sum(case((is_gemini, AiUsage.cached_tokens), else_=0)).label("cached_tokens"),
            func.max(AiUsage.created_at).label("last_at"),
        )
        .where(AiUsage.call_id.is_not(None), *conds)
        .group_by(AiUsage.call_id, AiUsage.portfolio_id)
        .subquery()
    )
    call_tot = (
        await session.execute(
            select(
                func.count(per_call.c.call_id),
                func.sum(per_call.c.cost),
                func.sum(per_call.c.stt_cost),
                func.sum(per_call.c.gemini_cost),
                func.sum(per_call.c.audio_seconds),
                func.count(per_call.c.audio_seconds),
            )
        )
    ).one()
    calls, call_cost, stt_cost, gem_call_cost, audio_sec, calls_with_audio = (
        int(call_tot[0] or 0), _f(call_tot[1]), _f(call_tot[2]), _f(call_tot[3]),
        _f(call_tot[4]), int(call_tot[5] or 0),
    )
    # Per minute only over calls whose audio length is known.
    cost_with_audio = _f(
        await session.scalar(
            select(func.sum(per_call.c.cost)).where(per_call.c.audio_seconds.is_not(None))
        )
    )

    tot = (
        await session.execute(
            select(
                func.sum(cost),
                func.sum(saved),
                func.count(),
                func.sum(case((is_gemini, AiUsage.input_tokens), else_=0)),
                func.sum(case((is_gemini, AiUsage.cached_tokens), else_=0)),
                func.sum(AiUsage.output_tokens),
                func.sum(AiUsage.thinking_tokens),
                func.sum(case((AiUsage.call_id.is_(None), cost), else_=0.0)),
            ).where(*conds)
        )
    ).one()
    total_cost, total_saved, requests = _f(tot[0]), _f(tot[1]), int(tot[2] or 0)
    input_tokens, cached_tokens = int(tot[3] or 0), int(tot[4] or 0)
    other_cost = _f(tot[7])
    minutes = audio_sec / 60

    names: dict[Any, str] = {
        r[0]: r[1] for r in (await session.execute(select(Portfolio.id, Portfolio.name))).all()
    }

    by_process_rows = (
        await session.execute(
            select(
                AiUsage.portfolio_id,
                func.count(func.distinct(AiUsage.call_id)),
                func.sum(cost),
                func.sum(saved),
                func.sum(case((is_gemini, AiUsage.input_tokens), else_=0)),
                func.sum(case((is_gemini, AiUsage.cached_tokens), else_=0)),
            )
            .where(*conds)
            .group_by(AiUsage.portfolio_id)
        )
    ).all()
    minutes_by_process: dict[Any, Any] = {
        r[0]: r[1]
        for r in (
            await session.execute(
                select(per_call.c.portfolio_id, func.sum(per_call.c.audio_seconds))
                .group_by(per_call.c.portfolio_id)
            )
        ).all()
    }
    by_process: list[dict[str, Any]] = []
    for pid, n_calls, p_cost, p_saved, p_in, p_cached in by_process_rows:
        p_minutes = _f(minutes_by_process.get(pid)) / 60
        by_process.append(
            {
                "portfolio_id": pid,
                "name": names.get(pid) if pid else None,
                "calls": int(n_calls or 0),
                "audio_minutes": p_minutes,
                "cost": _f(p_cost),
                "cost_per_call": _ratio(_f(p_cost), int(n_calls or 0)),
                "cost_per_minute": _ratio(_f(p_cost), p_minutes),
                "saved": _f(p_saved),
                "cache_hit_pct": _ratio(100 * int(p_cached or 0), int(p_in or 0)),
            }
        )
    by_process.sort(key=lambda r: r["cost"], reverse=True)

    by_step = [
        {
            "step": step,
            "provider": provider,
            "requests": int(n or 0),
            "cost": _f(c),
            "input_tokens": int(i or 0),
            "cached_tokens": int(ca or 0),
            "output_tokens": int(o or 0),
            "thinking_tokens": int(t or 0),
        }
        for step, provider, n, c, i, ca, o, t in (
            await session.execute(
                select(
                    AiUsage.step, AiUsage.provider, func.count(), func.sum(cost),
                    func.sum(AiUsage.input_tokens), func.sum(AiUsage.cached_tokens),
                    func.sum(AiUsage.output_tokens), func.sum(AiUsage.thinking_tokens),
                )
                .where(*conds)
                .group_by(AiUsage.step, AiUsage.provider)
                .order_by(func.sum(cost).desc())
            )
        ).all()
    ]
    by_model = [
        {"model": m, "thinking_level": t, "requests": int(n or 0), "cost": _f(c)}
        for m, t, n, c in (
            await session.execute(
                select(AiUsage.model, AiUsage.thinking_level, func.count(), func.sum(cost))
                .where(*conds)
                .group_by(AiUsage.model, AiUsage.thinking_level)
                .order_by(func.sum(cost).desc())
            )
        ).all()
    ]

    recent_rows = (
        await session.execute(
            select(per_call, Call.original_filename, Call.ai_model,
                   Call.thinking_level, Call.transcription_model)
            .join(Call, Call.id == per_call.c.call_id, isouter=True)
            .order_by(per_call.c.last_at.desc())
            .limit(RECENT_CALLS)
        )
    ).mappings().all()
    recent = [
        {
            "call_id": r["call_id"],
            "filename": r["original_filename"],
            "process": names.get(r["portfolio_id"]) if r["portfolio_id"] else None,
            "processed_at": r["last_at"],
            "audio_minutes": _f(r["audio_seconds"]) / 60 if r["audio_seconds"] else None,
            "transcription_cost": _f(r["stt_cost"]),
            "ai_cost": _f(r["gemini_cost"]),
            "cost": _f(r["cost"]),
            "saved": _f(r["saved"]),
            "cache_hit_pct": _ratio(
                100 * int(r["cached_tokens"] or 0), int(r["input_tokens"] or 0)
            ),
            "ai_model": r["ai_model"],
            "thinking_level": r["thinking_level"],
            "transcription_model": r["transcription_model"],
        }
        for r in recent_rows
    ]

    return {
        "days": days,
        "since": since,
        "prices_checked": PRICES_CHECKED,
        "totals": {
            "cost": total_cost,
            "call_cost": call_cost,
            "transcription_cost": stt_cost,
            "ai_cost": gem_call_cost,
            "other_cost": other_cost,  # Ask AI and knowledge-base checks: no call
            "saved": total_saved,
            "requests": requests,
            "calls": calls,
            "audio_minutes": minutes,
            "cost_per_call": _ratio(call_cost, calls),
            "transcription_per_call": _ratio(stt_cost, calls),
            "ai_per_call": _ratio(gem_call_cost, calls),
            "cost_per_minute": _ratio(cost_with_audio, minutes),
            "calls_with_audio_length": calls_with_audio,
            "input_tokens": input_tokens,
            "cached_tokens": cached_tokens,
            "output_tokens": int(tot[5] or 0),
            "thinking_tokens": int(tot[6] or 0),
            "cache_hit_pct": _ratio(100 * cached_tokens, input_tokens),
            "saved_pct": _ratio(100 * total_saved, total_cost + total_saved),
        },
        "by_process": by_process,
        "by_step": by_step,
        "by_model": by_model,
        "recent_calls": recent,
    }
