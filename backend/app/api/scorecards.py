"""QA scorecard builder API: templates, CRUD, versioning, the in-use switch.

Permissions mirror the checklist builder so nobody needs a new role: view = CHECKLIST_VIEW,
create/edit/switch = CHECKLIST_MANAGE (supervisors), delete = CHECKLIST_DELETE (admin only).

JSON import/export needs no endpoint of its own: an export is the scorecard detail, and an
import is a normal create with the file's contents, so both go through the same validation.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import record_audit
from app.authz import AuthContext, authorize
from app.db import get_session
from app.models import CallAudit, Scorecard, ScorecardItem
from app.rbac import Action
from app.scorecards import service
from app.scorecards.schemas import (
    CallTypeOut,
    InUseIn,
    MetricOut,
    ScorecardDetailOut,
    ScorecardIn,
    ScorecardItemOut,
    ScorecardOut,
    TemplateOut,
)
from app.scorecards.templates import TEMPLATES, template_payload

router = APIRouter(tags=["scorecards"])


def _call_types(body: ScorecardIn) -> list[dict[str, Any]] | None:
    return None if body.call_types is None else [c.model_dump() for c in body.call_types]


def _summary(sc: Scorecard, rows: list[ScorecardItem], used: bool) -> dict[str, Any]:
    items = service.only_items(rows)  # the tracked metrics are counted apart
    return {
        "id": sc.id,
        "family_id": sc.family_id,
        "name": sc.name,
        "version": sc.version,
        "in_use": sc.in_use,
        "pass_threshold": sc.pass_threshold,
        "item_count": len(items),
        "total_weight": round(sum(i.weight for i in items), 2),
        "hrd_count": sum(1 for i in items if i.severity == "HRD"),
        "monitor_count": sum(1 for i in items if i.auditable and not i.scored),
        "metric_count": len(rows) - len(items),
        "process_brief": sc.process_brief,
        "used": used,
        "created_at": sc.created_at,
        "updated_at": sc.updated_at,
    }


async def _detail(session: AsyncSession, sc: Scorecard) -> ScorecardDetailOut:
    rows = await service.get_items(session, sc.id)
    used = await service.is_used(session, sc.id)
    return ScorecardDetailOut(
        **_summary(sc, rows, used),
        items=[ScorecardItemOut.model_validate(i) for i in service.only_items(rows)],
        metrics=[
            MetricOut(id=m.id, text=m.text, guidance=m.guidance, reasons=list(m.reasons or []))
            for m in service.only_metrics(rows)
        ],
        call_types=[CallTypeOut(**c) for c in service.effective_call_types(sc)],
    )


async def _require(session: AsyncSession, pid: uuid.UUID, sid: uuid.UUID) -> Scorecard:
    sc = await service.get_scorecard(session, pid, sid)
    if sc is None or sc.status == "deleted":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="scorecard not found")
    return sc


@router.get("/portfolios/{pid}/scorecard-templates", response_model=list[TemplateOut])
async def list_templates(
    pid: uuid.UUID,
    _ctx: Annotated[AuthContext, Depends(authorize(Action.CHECKLIST_VIEW))],
) -> list[TemplateOut]:
    """Built-in per-process scorecards to start from (the supervisor edits a copy)."""
    return [TemplateOut(**template_payload(t)) for t in TEMPLATES]


@router.get("/portfolios/{pid}/scorecards", response_model=list[ScorecardOut])
async def list_scorecards(
    pid: uuid.UUID,
    _ctx: Annotated[AuthContext, Depends(authorize(Action.CHECKLIST_VIEW))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> list[ScorecardOut]:
    scorecards = await service.list_scorecards(session, pid)
    if not scorecards:
        return []
    ids = [sc.id for sc in scorecards]
    item_rows = await session.scalars(
        select(ScorecardItem).where(ScorecardItem.scorecard_id.in_(ids))
    )
    items_by: dict[uuid.UUID, list[ScorecardItem]] = {}
    for item in item_rows:
        items_by.setdefault(item.scorecard_id, []).append(item)
    used_ids = set(
        await session.scalars(
            select(CallAudit.scorecard_id)
            .where(CallAudit.scorecard_id.in_(ids))
            .group_by(CallAudit.scorecard_id)
            .having(func.count() > 0)
        )
    )
    return [
        ScorecardOut(**_summary(sc, items_by.get(sc.id, []), sc.id in used_ids))
        for sc in scorecards
    ]


@router.post(
    "/portfolios/{pid}/scorecards",
    response_model=ScorecardDetailOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_scorecard(
    pid: uuid.UUID,
    body: ScorecardIn,
    ctx: Annotated[AuthContext, Depends(authorize(Action.CHECKLIST_MANAGE))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ScorecardDetailOut:
    sc = await service.create_scorecard(
        session,
        pid,
        name=body.name,
        items=[i.model_dump() for i in body.items],
        pass_threshold=body.pass_threshold,
        in_use=body.in_use,
        process_brief=body.process_brief,
        metrics=[m.model_dump() for m in body.metrics],
        call_types=_call_types(body),
    )
    await record_audit(
        session, actor_id=ctx.user.id, action="scorecard.create",
        entity="scorecard", entity_id=sc.id,
        meta={"name": sc.name, "items": len(body.items), "in_use": sc.in_use},
    )
    await session.commit()
    return await _detail(session, sc)


@router.get("/portfolios/{pid}/scorecards/{sid}", response_model=ScorecardDetailOut)
async def get_scorecard(
    pid: uuid.UUID,
    sid: uuid.UUID,
    _ctx: Annotated[AuthContext, Depends(authorize(Action.CHECKLIST_VIEW))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ScorecardDetailOut:
    return await _detail(session, await _require(session, pid, sid))


@router.put("/portfolios/{pid}/scorecards/{sid}", response_model=ScorecardDetailOut)
async def update_scorecard(
    pid: uuid.UUID,
    sid: uuid.UUID,
    body: ScorecardIn,
    ctx: Annotated[AuthContext, Depends(authorize(Action.CHECKLIST_MANAGE))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ScorecardDetailOut:
    """Save edits. A scorecard that has already scored calls is never changed in place: the
    edit is published as a new version, so every past score keeps the items it was scored on.
    The returned scorecard is therefore the one to keep showing (its id may be new)."""
    sc = await _require(session, pid, sid)
    if sc.status != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This is an older version. Open the current version to edit it.",
        )
    saved = await service.update_scorecard(
        session,
        sc,
        name=body.name,
        items=[i.model_dump() for i in body.items],
        pass_threshold=body.pass_threshold,
        process_brief=body.process_brief,
        metrics=[m.model_dump() for m in body.metrics],
        call_types=_call_types(body),
    )
    await record_audit(
        session, actor_id=ctx.user.id, action="scorecard.update",
        entity="scorecard", entity_id=saved.id,
        meta={"name": saved.name, "version": saved.version, "new_version": saved.id != sc.id},
    )
    await session.commit()
    return await _detail(session, saved)


@router.post("/portfolios/{pid}/scorecards/{sid}/in-use", response_model=ScorecardDetailOut)
async def set_in_use(
    pid: uuid.UUID,
    sid: uuid.UUID,
    body: InUseIn,
    ctx: Annotated[AuthContext, Depends(authorize(Action.CHECKLIST_MANAGE))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ScorecardDetailOut:
    """Switch scoring to this scorecard (or switch scoring off). Applies to calls processed
    from now on; calls already scored keep their score."""
    sc = await _require(session, pid, sid)
    if sc.status != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Only the current version can be used."
        )
    await service.set_in_use(session, sc, body.on)
    await record_audit(
        session, actor_id=ctx.user.id, action="scorecard.in_use",
        entity="scorecard", entity_id=sc.id, meta={"on": body.on},
    )
    await session.commit()
    return await _detail(session, sc)


@router.delete("/portfolios/{pid}/scorecards/{sid}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_scorecard(
    pid: uuid.UUID,
    sid: uuid.UUID,
    ctx: Annotated[AuthContext, Depends(authorize(Action.CHECKLIST_DELETE))],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> None:
    """Remove a scorecard from the builder. Soft delete: calls it already scored keep their
    scores and their item-by-item breakdown."""
    sc = await _require(session, pid, sid)
    await service.soft_delete(session, sc)
    await record_audit(
        session, actor_id=ctx.user.id, action="scorecard.delete",
        entity="scorecard", entity_id=sc.id, meta={"name": sc.name},
    )
    await session.commit()
