"""Admin: which Gemini service the AI requests go to (see app.judge.provider).

A switch is saved only after the chosen service answers a tiny request with every AI model
the processes use, so a missing key, a project without access or a model the region lacks
shows up here, not as failed calls. The worker picks it up for its
next batch of jobs, within about 15 seconds; jobs already running finish where they started.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

import structlog
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import record_audit
from app.authz import AuthContext, authorize_org
from app.config import settings
from app.db import get_session
from app.judge import provider
from app.models import AppSetting, Portfolio
from app.orchestration.retry import describe_error
from app.processing import ai_model_or_default
from app.rbac import Action

router = APIRouter(tags=["admin"])
log = structlog.get_logger("ai_provider")

_NAMES = {provider.DEVELOPER: "The Gemini API", provider.VERTEX: "Vertex AI"}


async def _models_in_use(session: AsyncSession) -> list[str]:
    """The AI models the processes use, and the default a new process gets."""
    stored = (await session.scalars(select(Portfolio.ai_model).distinct())).all()
    return sorted({ai_model_or_default(m) for m in stored} | {ai_model_or_default(None)})


class ProviderIn(BaseModel):
    backend: Literal["developer", "vertex"]
    location: str = "global"


async def _state(session: AsyncSession) -> dict[str, Any]:
    wanted, row = await provider.chosen(session, settings)
    in_use = provider.effective(settings, wanted)
    return {
        "backend": wanted.backend,
        "location": wanted.location,
        "in_use": in_use.as_dict() if in_use else None,
        "chosen_by_admin": row is not None,
        "updated_by": row.updated_by if row else None,
        "updated_at": row.updated_at.isoformat() if row else None,
        "available": provider.available(settings),
        "vertex_project": settings.vertex_project or None,
        "locations": list(provider.LOCATIONS),
    }


@router.get("/admin/ai-provider")
async def get_ai_provider(
    _ctx: Annotated[AuthContext, Depends(authorize_org(Action.USER_MANAGE))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """The service chosen, the one in use (they differ when the chosen one has no key on
    the server), and which services have keys."""
    return await _state(session)


@router.put("/admin/ai-provider")
async def set_ai_provider(
    body: ProviderIn,
    ctx: Annotated[AuthContext, Depends(authorize_org(Action.USER_MANAGE))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """Check the service answers, then make it the one every AI step uses."""
    location = body.location.strip().lower() if body.backend == provider.VERTEX else "global"
    if location not in provider.LOCATIONS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"Choose where Vertex AI runs: {', '.join(provider.LOCATIONS)}.",
        )
    if not provider.available(settings)[body.backend]:
        missing = "GOOGLE_SERVICE_ACCOUNT_JSON" if body.backend == provider.VERTEX else (
            "GEMINI_API_KEY"
        )
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"{_NAMES[body.backend]} has no key on the server yet. Add "
            f"{missing} to both Railway services (API and worker), then try again.",
        )
    chosen = provider.Provider(body.backend, location)
    client = provider.client_for(settings, chosen)
    for model in await _models_in_use(session):
        try:
            await provider.check(client, model)
        except Exception as exc:  # noqa: BLE001 — shown to the admin; nothing is switched
            log.warning("ai_provider.check_failed", backend=chosen.backend, location=location,
                        model=model, error=describe_error(exc)[:500])
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY,
                f"{_NAMES[chosen.backend]} didn't answer with {model}, so nothing was "
                f"switched: {describe_error(exc)[:300]}",
            ) from exc

    row = await session.get(AppSetting, provider.SETTING_KEY)
    if row is None:
        row = AppSetting(key=provider.SETTING_KEY, value=chosen.as_dict())
        session.add(row)
    else:
        row.value = chosen.as_dict()
    row.updated_by = ctx.user.email
    await record_audit(
        session, actor_id=ctx.user.id, action="ai_provider.set", entity="app_settings",
        meta=chosen.as_dict(),
    )
    await session.commit()
    await session.refresh(row)
    provider.invalidate()
    log.info("ai_provider.switched", backend=chosen.backend, location=location,
             by=ctx.user.email)
    return await _state(session)
