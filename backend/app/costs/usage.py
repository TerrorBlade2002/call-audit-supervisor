"""Per-request AI usage and cost: recorded where each AI request is made, stored per call.

Each Gemini response reports its token counts (input, the part of the input read from the
implicit cache, output, thinking). Each transcription has an audio duration. Both are costed
on the spot with ``app.costs.prices`` and collected for the job being worked on; the worker
stores them when the job step ends, whether it succeeded or failed (a failed step was still
billed for the requests it made).

Collection uses a context variable, so the AI clients need no extra parameters: a request
made outside a collecting scope (a script, a test) is only logged.
"""

from __future__ import annotations

import contextvars
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.costs.prices import (
    PRICES_CHECKED,
    audio_seconds_from_tokens,
    gemini_price,
    stt_hourly,
)

log = structlog.get_logger("ai.usage")

GEMINI = "gemini"
ASSEMBLYAI = "assemblyai"
TRANSCRIPTION = "transcription"


@dataclass
class UsageEvent:
    provider: str
    step: str
    model: str
    cost_usd: float
    saved_usd: float = 0.0
    thinking_level: str | None = None
    backend: str | None = None
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    audio_tokens: int = 0
    audio_seconds: float | None = None
    prices: dict[str, Any] = field(default_factory=dict)


_collector: contextvars.ContextVar[list[UsageEvent] | None] = contextvars.ContextVar(
    "ai_usage_collector", default=None
)


@contextmanager
def collect_usage() -> Iterator[list[UsageEvent]]:
    """Collect every AI request made inside this scope (and in tasks it starts)."""
    events: list[UsageEvent] = []
    token = _collector.set(events)
    try:
        yield events
    finally:
        _collector.reset(token)


def _emit(event: UsageEvent) -> UsageEvent:
    events = _collector.get()
    if events is not None:
        events.append(event)
    log.info(
        "ai.usage",
        provider=event.provider, step=event.step, model=event.model,
        input_tokens=event.input_tokens, cached_tokens=event.cached_tokens,
        output_tokens=event.output_tokens, thinking_tokens=event.thinking_tokens,
        audio_seconds=event.audio_seconds, cost_usd=round(event.cost_usd, 6),
        saved_usd=round(event.saved_usd, 6),
    )
    return event


def _int(value: Any) -> int:
    return int(value or 0)


def record_gemini(
    response: Any,
    *,
    step: str,
    model: str,
    thinking: str | None = None,
    backend: str | None = None,
    regional: bool | None = None,
    client: Any = None,
) -> UsageEvent | None:
    """Cost one Gemini response from its ``usage_metadata``. None when it reports none.

    ``backend`` / ``regional`` come from the ``client`` that made the request (a regional
    Vertex endpoint costs 10% more than the global one), else the configured service."""
    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return None
    api = getattr(client, "_api_client", None)
    if api is not None:
        vertex = bool(getattr(api, "vertexai", False))
        if backend is None:
            backend = "vertex" if vertex else "developer"
        if regional is None:
            regional = vertex and str(getattr(api, "location", "") or "global") != "global"
    if backend is None or regional is None:
        from app.config import get_settings

        settings = get_settings()
        if backend is None:
            backend = "vertex" if settings.uses_vertex else "developer"
        if regional is None:
            regional = settings.vertex_regional
    prompt = _int(getattr(usage, "prompt_token_count", 0))
    cached = min(_int(getattr(usage, "cached_content_token_count", 0)), prompt)
    output = _int(getattr(usage, "candidates_token_count", 0))
    thoughts = _int(getattr(usage, "thoughts_token_count", 0))
    audio_tokens = 0
    for detail in getattr(usage, "prompt_tokens_details", None) or []:
        modality = getattr(getattr(detail, "modality", None), "value", None) or str(
            getattr(detail, "modality", "")
        )
        if modality.upper().endswith("AUDIO"):
            audio_tokens += _int(getattr(detail, "token_count", 0))

    price, exact = gemini_price(model, datetime.now(UTC).date(), regional=regional)
    per = 1_000_000
    cost = (
        (prompt - cached) * price.input + cached * price.cached_input
        + (output + thoughts) * price.output
    ) / per
    saved = cached * (price.input - price.cached_input) / per
    return _emit(
        UsageEvent(
            provider=GEMINI, step=step, model=model, thinking_level=thinking, backend=backend,
            input_tokens=prompt, cached_tokens=cached, output_tokens=output,
            thinking_tokens=thoughts, audio_tokens=audio_tokens,
            audio_seconds=audio_seconds_from_tokens(model, audio_tokens) if audio_tokens else None,
            cost_usd=cost, saved_usd=saved,
            prices={**price.as_dict(), "exact": exact, "regional": regional,
                    "checked": PRICES_CHECKED},
        )
    )


def record_transcription(
    *, duration_sec: float | None, model: str | None, pii_text: bool, pii_audio: bool
) -> UsageEvent | None:
    """Cost one transcription (billed per hour of audio, add-ons stack)."""
    if not duration_sec:
        return None
    rates = stt_hourly(model, pii_text=pii_text, pii_audio=pii_audio)
    hourly = sum(rates.values())
    return _emit(
        UsageEvent(
            provider=ASSEMBLYAI, step=TRANSCRIPTION, model=model or "assemblyai-stt-3-7",
            audio_seconds=float(duration_sec), cost_usd=float(duration_sec) / 3600 * hourly,
            prices={"unit": "USD per audio hour", **rates, "checked": PRICES_CHECKED},
        )
    )


async def store_usage(
    session: AsyncSession,
    events: list[UsageEvent],
    *,
    portfolio_id: uuid.UUID | None,
    call_id: uuid.UUID | None = None,
) -> None:
    """Add the collected events to the session (the caller commits). A call's transcription
    is billed once, so a second one (a retried step that fetched it again) is not stored.

    Written in a savepoint: a cost row that cannot be saved (say the call was deleted while
    it was being processed) is logged and dropped, never allowed to undo the job step."""
    from app.models import AiUsage

    if not events:
        return
    await session.flush()  # the caller's own changes: their errors are theirs, not ours
    try:
        async with session.begin_nested():
            stt_already = False
            if call_id is not None and any(e.provider == ASSEMBLYAI for e in events):
                stt_already = (
                    await session.scalar(
                        select(AiUsage.id).where(
                            AiUsage.call_id == call_id, AiUsage.provider == ASSEMBLYAI
                        ).limit(1)
                    )
                ) is not None
            for e in events:
                if e.provider == ASSEMBLYAI and stt_already:
                    continue
                session.add(
                    AiUsage(
                        portfolio_id=portfolio_id, call_id=call_id, provider=e.provider,
                        step=e.step, model=e.model, thinking_level=e.thinking_level,
                        backend=e.backend, input_tokens=e.input_tokens,
                        cached_tokens=e.cached_tokens, output_tokens=e.output_tokens,
                        thinking_tokens=e.thinking_tokens, audio_tokens=e.audio_tokens,
                        audio_seconds=e.audio_seconds,
                        cost_usd=Decimal(str(round(e.cost_usd, 6))),
                        saved_usd=Decimal(str(round(e.saved_usd, 6))),
                        prices=e.prices,
                    )
                )
            await session.flush()
    except Exception as exc:  # noqa: BLE001 — cost tracking must never break processing
        log.warning(
            "ai.usage_store_failed", call_id=str(call_id) if call_id else None,
            events=len(events), error=str(exc)[:300],
        )
