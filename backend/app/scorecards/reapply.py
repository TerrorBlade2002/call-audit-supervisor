"""Apply the scorecard in use to calls that were already processed. Nothing is re-uploaded.

A stored audit can follow a changed scorecard in one of two ways, decided per call:

* **Recalculate** (instant, no AI). What the AI answered for an item depended on the item's
  wording, its guidance, whether partial marks exist, and the scorecard's process notes. If
  none of that changed for any item the current scorecard asks about, the stored outcomes
  are still the right answers and only the arithmetic moves: points, severity, scored versus
  monitor-only, the pass mark, items removed or re-ordered.
* **Re-judge** (one AI call per call). Something the AI's answer depends on changed, or an
  item or tracked metric is new. The call is queued for the QA audit alone, run on the
  transcript and recording already in storage. The AI is asked only about the entries that
  have no stored answer; every other answer, and the coaching note, is kept as it is
  (``audit.carry_over``). Only a change to the process notes puts every answer in question.
  Once retention has removed the media, re-judging is impossible and the audit is left
  exactly as it is.

Nothing here runs unless a supervisor asks for it: a score that feeds an incentive must not
change because somebody edited a scorecard.
"""

from __future__ import annotations

import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Call,
    CallAudit,
    CallAuditItem,
    Job,
    JobState,
    Scorecard,
    ScorecardItem,
)
from app.orchestration import queue
from app.processing import NO_TRANSCRIPTION
from app.scorecards import scoring
from app.scorecards.audit import (
    NON_AUDITABLE_REASON,
    JudgingKey,
    call_types_key,
    judging_key,
    norm_text,
    scorecard_call_types,
)
from app.scorecards.queries import AuditFilter, audit_conditions, call_conditions
from app.scorecards.service import get_in_use, get_items


def _can_rejudge(call: Call) -> bool:
    """The AI can judge this call again: its media is still stored, and it has a transcript or
    was audited from the recording alone (a process set to no transcription)."""
    return call.media_purged_at is None and (
        call.r2_transcript_uri is not None or call.transcription_model == NO_TRANSCRIPTION
    )


class NoScorecardInUse(Exception):
    """The portfolio has no scorecard switched on, so there is nothing to apply."""


@dataclass
class ReapplyResult:
    scorecard: Scorecard
    total: int = 0
    current: int = 0
    rescored: int = 0
    queued: int = 0
    queued_partial: int = 0  # of ``queued``: only the new or changed entries are judged
    unaudited: int = 0
    unavailable: int = 0
    busy: int = 0


def can_carry(
    old_card: Scorecard,
    old_items: list[ScorecardItem],
    new_card: Scorecard,
    new_items: list[ScorecardItem],
) -> bool:
    """True when a re-judge can keep some stored answers and ask the AI only for the rest."""
    if norm_text(old_card.process_brief) != norm_text(new_card.process_brief):
        return False
    have = {judging_key(i) for i in old_items if i.auditable}
    return any(judging_key(i) in have for i in new_items if i.auditable)


def can_recalculate(
    old_card: Scorecard,
    old_items: list[ScorecardItem],
    new_card: Scorecard,
    new_items: list[ScorecardItem],
) -> bool:
    """True when every item the new scorecard asks about already has a stored answer."""
    if norm_text(old_card.process_brief) != norm_text(new_card.process_brief):
        return False  # the notes the AI read have changed: every answer is in question
    if call_types_key(scorecard_call_types(old_card)) != call_types_key(
        scorecard_call_types(new_card)
    ):
        return False  # the call types the AI chose from changed: classify the call again
    have = Counter(judging_key(i) for i in old_items if i.auditable)
    need = Counter(judging_key(i) for i in new_items if i.auditable)
    return all(have[key] >= count for key, count in need.items())


async def recalculate(
    session: AsyncSession,
    audit: CallAudit,
    scorecard: Scorecard,
    new_items: list[ScorecardItem],
) -> None:
    """Re-score one stored audit against ``scorecard`` from its stored outcomes (no AI).

    The coaching note, the summary and the evidence are kept as they are; only the item
    rows and the totals are rebuilt. The caller has already checked ``can_recalculate``.
    """
    old_rows = (
        await session.execute(
            select(CallAuditItem, ScorecardItem)
            .join(ScorecardItem, ScorecardItem.id == CallAuditItem.scorecard_item_id)
            .where(CallAuditItem.audit_id == audit.id)
            .order_by(ScorecardItem.sort_order, ScorecardItem.id)
        )
    ).all()
    stored: dict[JudgingKey, list[CallAuditItem]] = defaultdict(list)
    for row, item in old_rows:
        if item.auditable:
            stored[judging_key(item)].append(row)

    specs: list[scoring.ItemSpec] = []
    outcomes: dict[uuid.UUID, str | None] = {}
    carried: dict[uuid.UUID, CallAuditItem] = {}
    for item in new_items:
        specs.append(
            scoring.ItemSpec(
                id=item.id,
                weight=item.weight,
                severity=item.severity,
                scoring=item.scoring,
                auditable=item.auditable,
                scored=item.scored,
            )
        )
        if item.auditable:
            matches = stored[judging_key(item)]
            if matches:
                source = matches.pop(0)
                outcomes[item.id] = source.outcome
                carried[item.id] = source
    summary = scoring.score(specs, outcomes)

    rebuilt = []
    for item_score in summary.items:
        source_row = carried.get(item_score.item_id)
        rebuilt.append(
            CallAuditItem(
                audit_id=audit.id,
                scorecard_item_id=item_score.item_id,
                outcome=item_score.outcome,
                awarded=item_score.awarded,
                possible=item_score.possible,
                evidence_quote=source_row.evidence_quote if source_row else None,
                evidence_offset_sec=source_row.evidence_offset_sec if source_row else None,
                reason=source_row.reason if source_row else NON_AUDITABLE_REASON,
                reason_category=source_row.reason_category if source_row else None,
            )
        )
    await session.execute(delete(CallAuditItem).where(CallAuditItem.audit_id == audit.id))
    session.add_all(rebuilt)
    audit.scorecard_id = scorecard.id
    audit.pass_threshold = scorecard.pass_threshold
    audit.score_pct = summary.score_pct
    audit.points_awarded = summary.points_awarded
    audit.points_possible = summary.points_possible
    audit.hrd_total = summary.hrd_total
    audit.hrd_failed = summary.hrd_failed
    await session.flush()


async def reapply(
    session: AsyncSession,
    f: AuditFilter,
    *,
    include_unaudited: bool = True,
    dry_run: bool = True,
) -> ReapplyResult:
    """Bring the calls in scope onto the scorecard in use; with ``dry_run`` only count."""
    scorecard = await get_in_use(session, f.portfolio_id)
    if scorecard is None:
        raise NoScorecardInUse
    new_items = await get_items(session, scorecard.id)
    result = ReapplyResult(scorecard=scorecard)
    done = JobState.DONE.value

    rows = (
        await session.execute(
            select(CallAudit, Call, Job.state)
            .join(Call, Call.id == CallAudit.call_id)
            .join(Job, Job.call_id == Call.id, isouter=True)
            .where(*audit_conditions(f))
        )
    ).all()

    recalculable: dict[uuid.UUID, bool] = {}  # per old scorecard version
    carriable: dict[uuid.UUID, bool] = {}
    to_recalculate: list[CallAudit] = []
    to_queue: list[uuid.UUID] = []
    for audit, call, state in rows:
        result.total += 1
        if state is not None and state != done:
            result.busy += 1
            continue
        if audit.scorecard_id == scorecard.id:
            result.current += 1
            continue
        if audit.scorecard_id not in recalculable:
            old_card = await session.get(Scorecard, audit.scorecard_id)
            old_items = await get_items(session, audit.scorecard_id)
            recalculable[audit.scorecard_id] = old_card is not None and can_recalculate(
                old_card, old_items, scorecard, new_items
            )
            carriable[audit.scorecard_id] = old_card is not None and can_carry(
                old_card, old_items, scorecard, new_items
            )
        if recalculable[audit.scorecard_id]:
            result.rescored += 1
            to_recalculate.append(audit)
        elif state == done and _can_rejudge(call):
            result.queued += 1
            result.queued_partial += int(carriable[audit.scorecard_id])
            to_queue.append(call.id)
        else:
            result.unavailable += 1

    # Calls that were processed before a scorecard was switched on (or with reports only).
    # A filter on the audit result cannot match a call that has no audit, so skip them then.
    if include_unaudited and not f.result:
        never_audited = (
            await session.scalars(
                select(Call.id)
                .join(Job, Job.call_id == Call.id)
                .join(CallAudit, CallAudit.call_id == Call.id, isouter=True)
                .where(
                    *call_conditions(f),
                    CallAudit.id.is_(None),
                    Job.state == done,
                    or_(
                        Call.r2_transcript_uri.isnot(None),
                        Call.transcription_model == NO_TRANSCRIPTION,
                    ),
                    Call.media_purged_at.is_(None),
                )
            )
        ).all()
        result.unaudited = len(never_audited)
        result.total += len(never_audited)
        to_queue.extend(never_audited)

    if not dry_run:
        for audit in to_recalculate:
            await recalculate(session, audit, scorecard, new_items)
        await queue.request_audit(session, to_queue)
        await session.flush()
    return result
