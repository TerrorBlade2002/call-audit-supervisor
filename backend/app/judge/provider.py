"""Which Gemini service the AI requests go to, as an admin chose it in the app.

* ``developer`` — the Gemini API (Google AI Studio), with GEMINI_API_KEY.
* ``vertex`` — Vertex AI (Google Cloud), with the service account in
  GOOGLE_SERVICE_ACCOUNT_JSON, at a location: ``global`` (the cheapest; Google picks where
  each request runs) or ``us`` (requests stay in the United States, at 10% more).

The choice is stored in ``app_settings`` (Admin → AI provider) and read again every few
seconds, so a switch reaches the worker's next batch of jobs with no deploy. Until an admin
chooses, GEMINI_BACKEND / GOOGLE_CLOUD_LOCATION decide, as before. The keys stay in the
environment: the setting only picks among the services that have one, and a choice whose key
has gone falls back to the other service rather than stopping the work.
"""

from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass
from typing import Any

import structlog
from google.genai import types
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import AppSetting

log = structlog.get_logger("ai_provider")

DEVELOPER = "developer"
VERTEX = "vertex"
SETTING_KEY = "ai_provider"
# Where Vertex AI may run the requests: the ones every model the processes can use (Helium,
# Hydrogen, 3.8 Flash) was checked on (2026-12-21). The EU multi-region lacks Helium.
LOCATIONS = ("global", "us")
REFRESH_SECONDS = 15.0
CHECK_TIMEOUT_SECONDS = 45.0


@dataclass(frozen=True)
class Provider:
    backend: str
    location: str = "global"

    @property
    def regional(self) -> bool:
        return self.backend == VERTEX and self.location != "global"

    def as_dict(self) -> dict[str, str]:
        return {"backend": self.backend, "location": self.location}


def available(settings: Settings) -> dict[str, bool]:
    """Which services have credentials on this server."""
    return {DEVELOPER: settings.developer_configured, VERTEX: settings.vertex_configured}


def _env_location(settings: Settings) -> str:
    return (settings.google_cloud_location or "global").strip().lower() or "global"


def env_default(settings: Settings) -> Provider:
    """The service the environment names (GEMINI_BACKEND), used until an admin chooses."""
    if settings.uses_vertex:
        return Provider(VERTEX, _env_location(settings))
    return Provider(DEVELOPER)


def parse(value: Any) -> Provider | None:
    """A stored choice, or None when it is missing or not one this release knows."""
    if not isinstance(value, dict):
        return None
    backend = str(value.get("backend") or "").strip().lower()
    if backend == DEVELOPER:
        return Provider(DEVELOPER)
    location = str(value.get("location") or "global").strip().lower()
    if backend == VERTEX and location in LOCATIONS:
        return Provider(VERTEX, location)
    return None


async def chosen(session: AsyncSession, settings: Settings) -> tuple[Provider, AppSetting | None]:
    """The provider to use as chosen (by an admin, else the environment), and the stored row."""
    row = await session.get(AppSetting, SETTING_KEY)
    picked = parse(row.value) if row is not None else None
    return (picked or env_default(settings)), (row if picked else None)


def effective(settings: Settings, wanted: Provider) -> Provider | None:
    """``wanted`` when its service has credentials here, else the other service, else None
    (no Gemini at all: the stubs are used)."""
    ok = available(settings)
    if ok[wanted.backend]:
        return wanted
    if ok[DEVELOPER]:
        return Provider(DEVELOPER)
    if ok[VERTEX]:
        location = _env_location(settings)
        return Provider(VERTEX, location if location in LOCATIONS else "global")
    return None


_clients: dict[Provider, Any] = {}


def client_for(settings: Settings, provider: Provider) -> Any:
    """The Gemini client for a provider, made on first use and reused (one per service)."""
    client = _clients.get(provider)
    if client is None:
        from app.judge.gemini import build_gemini_client

        client = _clients[provider] = build_gemini_client(
            settings, provider.backend, provider.location
        )
    return client


async def check(client: Any, model: str) -> None:
    """One tiny request, so a switch is only saved once the service answers."""
    from app.judge.gemini import cache_policy

    resp = await asyncio.wait_for(
        client.aio.models.generate_content(
            model=model,
            contents="Reply with the single word: ok",
            config=types.GenerateContentConfig(**cache_policy(client), temperature=0.0),
        ),
        CHECK_TIMEOUT_SECONDS,
    )
    if not (resp.text or "").strip():
        raise RuntimeError("the service answered with an empty response")


class ProviderSource:
    """The provider in effect, read from the database at most every ``refresh`` seconds."""

    def __init__(self, settings: Settings, *, refresh: float = REFRESH_SECONDS) -> None:
        self._settings = settings
        self._refresh = refresh
        self._read_at = -math.inf
        self._value: Provider | None = None
        self._reported: Provider | None = None

    def invalidate(self) -> None:
        self._read_at = -math.inf

    async def current(self) -> Provider | None:
        now = time.monotonic()
        if now - self._read_at >= self._refresh:
            from app.db import session_scope

            try:
                async with session_scope() as session:
                    wanted, _ = await chosen(session, self._settings)
            except Exception:  # noqa: BLE001 — keep the last known choice through a DB blip
                log.warning("ai_provider.read_failed", exc_info=True)
                if self._read_at > -math.inf:
                    return self._value
                wanted = env_default(self._settings)
            self._value = effective(self._settings, wanted)
            self._read_at = now
            if self._value != self._reported:
                log.info(
                    "ai_provider.in_use",
                    backend=self._value.backend if self._value else None,
                    location=self._value.location if self._value else None,
                    fallback=self._value != wanted,
                )
                self._reported = self._value
        return self._value


_api_source: ProviderSource | None = None


def _source(settings: Settings) -> ProviderSource:
    global _api_source
    if _api_source is None:
        _api_source = ProviderSource(settings)
    return _api_source


async def current_client(settings: Settings) -> Any | None:
    """For the API process (Ask AI, knowledge-base checks): the client of the provider in
    effect, or None when no Gemini service is configured."""
    provider = await _source(settings).current()
    return client_for(settings, provider) if provider is not None else None


def invalidate() -> None:
    """After an admin switch: this process reads the setting again on its next request."""
    if _api_source is not None:
        _api_source.invalidate()
