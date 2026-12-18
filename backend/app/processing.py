"""Per-portfolio processing settings: which transcription model and which Gemini model.

Both are admin-set on the portfolio and read live when a call is processed (the same rule as
the PII setting): change one, and every call processed from then on follows it. What actually
ran is recorded on the call (``calls.transcription_model`` / ``calls.ai_model``).

The choices are fixed lists on purpose. A model only joins a list after it has been checked
against the request this system sends it (audio, attached documents, JSON schema, thinking
level), so an admin cannot pick a model that fails on the first call.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Portfolio

# --- transcription -----------------------------------------------------------------------

STT_3_7 = "assemblyai-stt-3-7"
UNIVERSAL_2 = "universal-2"
NO_TRANSCRIPTION = "none"

DEFAULT_TRANSCRIPTION = STT_3_7

#: value -> (label shown to admins, one-line description)
TRANSCRIPTION_CHOICES: dict[str, tuple[str, str]] = {
    STT_3_7: (
        "AssemblyAI STT-3.7",
        "AssemblyAI's current model. Languages it does not cover fall back to Universal-2.",
    ),
    UNIVERSAL_2: (
        "Universal-2",
        "AssemblyAI's older, lower-cost model with the widest language coverage.",
    ),
    NO_TRANSCRIPTION: (
        "No transcription",
        "No transcript is made. The AI audits each call by listening to the recording.",
    ),
}

#: The provider's speech_models list per choice — a priority list: STT-3.7 handles every
#: language it supports and Universal-2 only the languages STT-3.7 does not.
_SPEECH_MODELS: dict[str, list[str]] = {
    STT_3_7: [STT_3_7, UNIVERSAL_2],
    UNIVERSAL_2: [UNIVERSAL_2],
}


def speech_models_for(choice: str) -> list[str]:
    """The provider request's speech_models for a transcription choice."""
    return list(_SPEECH_MODELS.get(choice, _SPEECH_MODELS[DEFAULT_TRANSCRIPTION]))


def transcribes(choice: str | None) -> bool:
    return (choice or DEFAULT_TRANSCRIPTION) != NO_TRANSCRIPTION


#: Shown where a transcript would be, for a call processed with no transcription.
NO_TRANSCRIPT_DETAIL = (
    "No transcript was made for this call: its process was set to no transcription, so the "
    "AI audited it by listening to the recording."
)


# --- Gemini ------------------------------------------------------------------------------

GEMINI_4_HYDROGEN = "gemini-4-hydrogen"
GEMINI_3_8_FLASH = "gemini-3.8-flash"

DEFAULT_AI_MODEL = GEMINI_4_HYDROGEN

AI_MODEL_CHOICES: dict[str, tuple[str, str]] = {
    GEMINI_4_HYDROGEN: ("Gemini 4 Hydrogen", "Google's Gemini 4 model."),
    GEMINI_3_8_FLASH: ("Gemini 3.8 Flash", "Google's Gemini 3.8 Flash model."),
}


# --- names kept out of what users see ----------------------------------------------------

# Model and vendor names appear only in Admin > process Settings and in logs. Anything else a
# user can read (call errors, upload warnings) goes through public_text first, because raw
# provider errors often quote the model ("models/gemini-... is not found").
_PUBLIC_SCRUB: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"models/[\w.\-]+", re.I), "the AI model"),
    (re.compile(r"\bgemini[\w.\-]*(?:\s+(?:\d+(?:\.\d+)?|pro|flash|hydrogen))*", re.I), "the AI"),
    (re.compile(r"\bassembly\s?ai[\w.\-]*", re.I), "the transcription service"),
    (re.compile(r"\b(?:stt-3[\w.\-]*|universal-\d[\w.\-]*)", re.I), "the transcription model"),
    (re.compile(r"\bgoogle(?:'s)?\b", re.I), "the AI provider"),
)


def public_text(text: str | None) -> str | None:
    """``text`` with model and vendor names replaced by neutral words, for anything shown to
    users outside Admin settings."""
    if not text:
        return text
    for pattern, neutral in _PUBLIC_SCRUB:
        text = pattern.sub(neutral, text)
    return text


def ai_model_or_default(value: str | None) -> str:
    """A stored model id, or the default when it is missing or no longer offered."""
    return value if value in AI_MODEL_CHOICES else DEFAULT_AI_MODEL


@dataclass(frozen=True)
class ProcessingSettings:
    transcription_model: str
    ai_model: str

    @property
    def transcribes(self) -> bool:
        return transcribes(self.transcription_model)


async def get_processing_settings(
    session: AsyncSession, portfolio_id: uuid.UUID
) -> ProcessingSettings:
    """This portfolio's settings, read at processing time. A missing portfolio (or a value no
    longer offered) falls back to the defaults."""
    row = (
        await session.execute(
            select(Portfolio.transcription_model, Portfolio.ai_model).where(
                Portfolio.id == portfolio_id
            )
        )
    ).first()
    stt = row[0] if row is not None and row[0] in TRANSCRIPTION_CHOICES else None
    return ProcessingSettings(
        transcription_model=stt or DEFAULT_TRANSCRIPTION,
        ai_model=ai_model_or_default(row[1] if row is not None else None),
    )
