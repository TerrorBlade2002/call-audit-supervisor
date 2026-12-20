"""Vendor price list for AI cost tracking (USD).

Every figure is the vendor's published list price, checked on 2026-12-20 against:

* Gemini (Developer API, Standard tier): https://aistudio.google.com/docs/pricing
* Gemini on Google Cloud (Vertex / Gemini platform):
  https://cloud.google.com/gemini-enterprise-agent-platform/generative-ai/pricing
  — the GLOBAL endpoint matches the Developer API; regional endpoints cost 10% more.
* AssemblyAI (pre-recorded): https://www.assemblyai.com/pricing (page dated 2026-12-11)

A price can change on a known date, so each model keeps a list of (effective-from, price)
entries; a request is costed at the price in effect on the day it ran, and the unit prices
used are stored with the request so history never changes when this list does.

Not modelled, because the API does not report the numbers needed:
* From 2027-01-12, writing a prefix into Gemini 4's implicit cache costs 1.25x the input
  price (Helium, Hydrogen). Responses report cache READS, not writes, so costs for those
  models will read slightly low from that date.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from typing import Any

PRICES_CHECKED = "2026-12-20"


@dataclass(frozen=True)
class GeminiPrice:
    """USD per 1M tokens. Audio input costs the same as text on these models."""

    input: float
    cached_input: float
    output: float  # includes thinking tokens

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), "unit": "USD per 1M tokens"}


_GEMINI_4 = GeminiPrice(input=1.50, cached_input=0.075, output=7.50)

#: model -> [(effective from, price)], oldest first.
GEMINI_PRICES: dict[str, list[tuple[date, GeminiPrice]]] = {
    "gemini-helium": [(date(2026, 12, 18), _GEMINI_4)],
    "gemini-4-hydrogen": [(date(2026, 11, 12), _GEMINI_4)],
    # Introductory price until the end of 2026, then double.
    "gemini-3.8-flash": [
        (date(2026, 1, 1), GeminiPrice(input=0.75, cached_input=0.075, output=3.75)),
        (date(2027, 1, 1), GeminiPrice(input=1.50, cached_input=0.15, output=7.50)),
    ],
}

#: Google Cloud regional (non-global) endpoints cost this much more than global.
REGIONAL_ENDPOINT_MULTIPLIER = 1.10

#: Audio tokens per second of recording (Gemini 4 models; older models use 32).
# Measured, not documented: Helium counted exactly 30 audio tokens per second of recording on
# 10 calls (2026-12-20), against 25 in the docs. Hydrogen is the documented figure, unverified.
# Only used to estimate call length when there is no transcript (whose duration is exact).
AUDIO_TOKENS_PER_SECOND = {"gemini-helium": 30, "gemini-4-hydrogen": 25}
DEFAULT_AUDIO_TOKENS_PER_SECOND = 32


def gemini_price(model: str, on: date, *, regional: bool = False) -> tuple[GeminiPrice, bool]:
    """The price of ``model`` on ``on``, and whether it is exact (False = an unknown model,
    priced as Gemini Helium so the total is never silently zero)."""
    entries = GEMINI_PRICES.get(model)
    exact = entries is not None
    if entries is None:
        entries = GEMINI_PRICES["gemini-helium"]
    price = entries[0][1]
    for start, p in entries:
        if start <= on:
            price = p
    if regional:
        m = REGIONAL_ENDPOINT_MULTIPLIER
        price = GeminiPrice(
            input=price.input * m, cached_input=price.cached_input * m, output=price.output * m
        )
    return price, exact


def audio_seconds_from_tokens(model: str, audio_tokens: int) -> float:
    return audio_tokens / AUDIO_TOKENS_PER_SECOND.get(model, DEFAULT_AUDIO_TOKENS_PER_SECOND)


# --- transcription ----------------------------------------------------------------------------

#: USD per hour of audio, pre-recorded.
STT_HOURLY: dict[str, float] = {
    "assemblyai-stt-3-7": 0.21,
    "universal-2": 0.15,
}
STT_DIARIZATION_HOURLY = 0.02  # speaker labels: always requested
STT_PII_TEXT_HOURLY = 0.08  # PII redaction of the transcript
STT_PII_AUDIO_HOURLY = 0.05  # beeped copy of the recording


def stt_hourly(model: str | None, *, pii_text: bool, pii_audio: bool) -> dict[str, float]:
    """The hourly rates that apply to one transcription, itemised."""
    base = STT_HOURLY.get(model or "", STT_HOURLY["assemblyai-stt-3-7"])
    rates = {"model": base, "speaker_labels": STT_DIARIZATION_HOURLY}
    if pii_text:
        rates["pii_text"] = STT_PII_TEXT_HOURLY
    if pii_audio:
        rates["pii_audio"] = STT_PII_AUDIO_HOURLY
    return rates
