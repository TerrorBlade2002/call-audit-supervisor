"""Run the quick audit for one call and store the result.

Three steps, deliberately separable so the pipeline can run the (slow) model call alongside
the detailed-report agents instead of after them:

    plan_audit   — DB read: which scorecard is in use, its items, the knowledge base text
    run_auditor  — the model call. Touches no database, so it is safe to run concurrently
    store_audit  — DB write: score the outcomes in code, replace the call's stored audit

The stored audit is everything the short report, the dashboard and the insights views need.
Nothing here reads the recording or transcript again later, which is what lets results
outlive the 30-day media purge.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.judge.gemini import AudioRef, KnowledgeBase
from app.judge.prompt_store import load_active_prompts
from app.judge.quick_audit import AuditItem, AuditItemResult, QuickAuditor, QuickAuditOut
from app.models import CallAudit, CallAuditItem, Scorecard, ScorecardItem
from app.scorecards import scoring
from app.scorecards.evidence import anchor_evidence
from app.scorecards.service import METRIC, effective_call_types, get_in_use, get_items
from app.stt import Transcript

# Hard caps on the coaching note. The prompt already asks for brevity; these make "short" a
# guarantee rather than a hope, so one verbose response cannot bloat a supervisor's screen.
MAX_SUMMARY_CHARS = 520
MAX_OUTCOME_CHARS = 60
MAX_BULLETS = 3
MAX_BULLET_CHARS = 180
MAX_INSTEAD_CHARS = 320
MAX_OBJECTIONS = 8
MAX_CELL_CHARS = 200
MAX_REBUTTAL_CHARS = 420
MAX_REASON_CHARS = 500
MAX_QUOTE_CHARS = 600

NON_AUDITABLE_REASON = (
    "Cannot be judged from a call recording. Check it in the CRM / system; it does not "
    "affect the score."
)
NO_RESULT_REASON = "The AI returned no result for this item, so it was left out of the score."
MAX_REASON_LABEL_CHARS = 80
MAX_CALL_TYPE_REASON_CHARS = 300

CallTypes = tuple[tuple[str, str], ...]  # (name, description), in display order


def scorecard_call_types(scorecard: Scorecard | None) -> CallTypes:
    return tuple((c["name"], c["description"]) for c in effective_call_types(scorecard))


def call_types_key(call_types: CallTypes) -> frozenset[tuple[str, str]]:
    """What the AI chose a call type from. Order does not matter; wording does."""
    return frozenset((norm_text(name), norm_text(desc)) for name, desc in call_types)


def pin_call_type(call_types: CallTypes, raw: object) -> str | None:
    """The call type exactly as the process names it, or None when the answer is not one
    of them. Counting calls by type only works when every call uses the same names."""
    label = norm_text(str(raw or ""))
    for name, _description in call_types:
        if norm_text(name) == label:
            return name
    return None
OTHER_REASON = "Other"

JudgingKey = tuple[str, str, str, str, tuple[str, ...]]


def norm_text(value: str | None) -> str:
    return " ".join((value or "").split()).casefold()


def judging_key(item: ScorecardItem) -> JudgingKey:
    """Everything about one item (or tracked metric) that the AI's answer depended on.

    Points, severity, scored / monitor-only and position are deliberately NOT part of it:
    changing those never needs the AI again. A metric's list of reasons is part of it,
    in any order, because the AI chose among them.
    """
    reasons = tuple(sorted(norm_text(r) for r in (item.reasons or [])))
    return (
        norm_text(item.text),
        norm_text(item.guidance),
        item.scoring.upper(),
        item.kind or "ITEM",
        reasons,
    )


def _reason_category(item: ScorecardItem, outcome: str, raw: object) -> str | None:
    """The reason a tracked metric was missed, pinned to the metric's own list.

    Counting "why" across calls only works when every call uses the same labels, so a
    label the AI did not copy exactly becomes "Other" rather than a category of its own.
    """
    if item.kind != METRIC or outcome != "NO":
        return None
    label = " ".join(str(raw or "").split())
    options = [str(r) for r in (item.reasons or [])]
    if options:
        for option in options:
            if option.casefold() == label.casefold():
                return option
        return OTHER_REASON
    return _clip(label, MAX_REASON_LABEL_CHARS) or OTHER_REASON


def _clip(value: object, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


_EMPTY_QUOTES = {"", "null", "none", "na", "n/a", "nil", "no evidence"}


def _quote(value: object) -> str | None:
    """An evidence quote, or None when the model wrote a placeholder instead of one."""
    text = _clip(value, MAX_QUOTE_CHARS)
    if text.strip(" :;.,-–—\"'`").lower() in _EMPTY_QUOTES:
        return None
    return text


@dataclass(frozen=True)
class AuditPlan:
    """Everything the auditor needs for one call, resolved up front from the database."""

    scorecard_id: uuid.UUID
    pass_threshold: int
    items: list[ScorecardItem]  # every item, in scorecard order
    refs: dict[str, uuid.UUID]  # short ref shown to the model ("Q3") -> scorecard item id
    agent_items: list[AuditItem]  # the auditable items only, as the model sees them
    kb: KnowledgeBase | None  # the process's documents, attached as files
    process_brief: str | None = None  # the scorecard's notes about the process
    system_prompt: str | None = None  # Agent Studio override; None = built-in prompt
    call_types: CallTypes = ()  # what to classify the call as; () = do not classify


async def plan_audit(
    session: AsyncSession,
    *,
    portfolio_id: uuid.UUID,
    kb: KnowledgeBase | None = None,
    agent_id: uuid.UUID | None = None,
) -> AuditPlan | None:
    """The audit to run for a call in this portfolio, or None when scoring is switched off.

    Reads the scorecard that is in use *now*, at processing time (same rule as the PII
    setting): switch scorecards and every call processed afterwards follows the new one.
    """
    scorecard: Scorecard | None = await get_in_use(session, portfolio_id)
    if scorecard is None:
        return None
    items = await get_items(session, scorecard.id)
    if not items:
        return None

    refs: dict[str, uuid.UUID] = {}
    agent_items: list[AuditItem] = []
    metric_no = 0
    for position, item in enumerate(items, start=1):
        if not item.auditable:
            continue  # never sent to the model: it cannot be judged from a recording
        if item.kind == METRIC:
            metric_no += 1
            ref = f"M{metric_no}"  # numbered apart, so the model cannot mix them up
        else:
            ref = f"Q{position}"
        refs[ref] = item.id
        agent_items.append(
            AuditItem(
                ref=ref,
                text=item.text,
                weight=item.weight,
                severity=item.severity,
                scoring=item.scoring,
                guidance=item.guidance or "",
                kind=item.kind,
                reasons=tuple(str(r) for r in (item.reasons or [])),
            )
        )
    # The knowledge base (resolved by the caller) is always offered: the "rebuttal that works"
    # column is only as good as the client's own scripts, whichever report option was chosen.
    # An admin-authored prompt for this agent (Agent Studio), most specific scope first:
    # folder, then process, then global. None = the built-in prompt.
    prompts = await load_active_prompts(session, portfolio_id, agent_id)
    return AuditPlan(
        scorecard_id=scorecard.id,
        pass_threshold=scorecard.pass_threshold,
        items=items,
        refs=refs,
        agent_items=agent_items,
        kb=kb,
        process_brief=scorecard.process_brief,
        system_prompt=prompts.get("qa_audit"),
        call_types=scorecard_call_types(scorecard),
    )


async def run_auditor(
    plan: AuditPlan,
    auditor: QuickAuditor,
    *,
    transcript: Transcript | None,
    audio: AudioRef | None,
    model: str | None = None,
    thinking: str | None = None,
) -> QuickAuditOut:
    """The model call, with its evidence pinned to the transcript. No database access
    (safe to run alongside the report agents)."""
    out = await auditor.audit(
        transcript=transcript,
        items=plan.agent_items,
        audio=audio,
        kb=plan.kb,
        system_prompt=plan.system_prompt,
        process_brief=plan.process_brief,
        call_types=list(plan.call_types) or None,
        model=model,
        thinking=thinking,
    )
    return anchor_evidence(out, transcript)


async def carry_over(
    session: AsyncSession, *, call_id: uuid.UUID, plan: AuditPlan
) -> tuple[AuditPlan, QuickAuditOut] | None:
    """Split a re-audit into "already answered" and "still to judge".

    When a scorecard gains or rewords an entry, only that entry needs the AI. Every other
    answer on the call's stored audit is still the right one, and judging it again would
    let an unrelated edit (adding a tracked metric, say) move a score that feeds an
    incentive.

    Returns the plan narrowed to the entries with no stored answer, together with the
    stored answers and coaching note that the new results are merged into. Returns None
    when everything has to be judged: the call has no audit yet, the process notes changed
    (every answer is in question), or nothing could be carried over.
    """
    audit = await session.scalar(select(CallAudit).where(CallAudit.call_id == call_id))
    if audit is None:
        return None
    previous = await session.get(Scorecard, audit.scorecard_id)
    current = await session.get(Scorecard, plan.scorecard_id)
    if (
        previous is None
        or current is None
        or norm_text(previous.process_brief) != norm_text(current.process_brief)
    ):
        return None
    rows = (
        await session.execute(
            select(CallAuditItem, ScorecardItem)
            .join(ScorecardItem, ScorecardItem.id == CallAuditItem.scorecard_item_id)
            .where(CallAuditItem.audit_id == audit.id)
            .order_by(ScorecardItem.sort_order, ScorecardItem.id)
        )
    ).all()
    stored: dict[JudgingKey, list[CallAuditItem]] = defaultdict(list)
    for row, item in rows:
        if item.auditable:
            stored[judging_key(item)].append(row)

    by_id = {item.id: item for item in plan.items}
    kept: list[AuditItemResult] = []
    pending: list[AuditItem] = []
    for agent_item in plan.agent_items:
        matches = stored[judging_key(by_id[plan.refs[agent_item.ref]])]
        if not matches:
            pending.append(agent_item)
            continue
        row = matches.pop(0)
        kept.append(
            AuditItemResult.model_validate(
                {
                    "item_id": agent_item.ref,
                    "outcome": row.outcome,
                    "evidence_quote": row.evidence_quote or "",
                    "evidence_offset_sec": row.evidence_offset_sec,
                    "evidence_end_sec": row.evidence_end_sec,
                    "quote_verified": row.quote_verified,
                    "reason": row.reason or "",
                    "reason_category": row.reason_category or "",
                    "needs_review": row.needs_review,
                    "review_reason": row.review_reason or "",
                }
            )
        )
    # The call type is asked again only when the list of types changed.
    classify = bool(plan.call_types) and call_types_key(
        scorecard_call_types(previous)
    ) != call_types_key(plan.call_types)
    if not kept or (not pending and not classify):
        return None
    feedback = audit.feedback or {}
    note = QuickAuditOut.model_validate(
        {
            "executive_summary": audit.executive_summary or "",
            "call_outcome": audit.call_outcome or "",
            "agent_speaker": str(feedback.get("agent_speaker") or ""),
            "did_well": list(feedback.get("did_well") or []),
            "improve": list(feedback.get("improve") or []),
            "objections": list(feedback.get("objections") or []),
            "call_type": "" if classify else audit.call_type or "",
            "call_type_reason": "" if classify else str(feedback.get("call_type_reason") or ""),
        }
    )
    note.items = kept
    narrowed = replace(plan, agent_items=pending, call_types=plan.call_types if classify else ())
    return narrowed, note


def build_feedback(out: QuickAuditOut) -> dict[str, Any]:
    """The coaching note as stored JSON, with the length budgets enforced."""
    did_well = [_clip(b, MAX_BULLET_CHARS) for b in out.did_well if str(b).strip()]
    improve = [
        {
            "issue": _clip(p.issue, MAX_BULLET_CHARS),
            "instead": _clip(p.instead, MAX_INSTEAD_CHARS),
        }
        for p in out.improve
        if p.issue.strip()
    ]
    objections = [
        {
            "objection": _clip(o.objection, MAX_CELL_CHARS),
            "category": _clip(o.category, 40).lower(),
            "handling": o.handling,
            "agent_did": _clip(o.agent_did, MAX_CELL_CHARS),
            "missing": _clip(o.missing, MAX_CELL_CHARS),
            "rebuttal": _clip(o.rebuttal, MAX_REBUTTAL_CHARS),
            "start_sec": o.start_sec,
            "end_sec": o.end_sec,
        }
        for o in out.objections
        if o.objection.strip()
    ]
    # Kept only when it is short enough to be a diarization label, never free text.
    speaker = str(out.agent_speaker or "").strip().upper()
    return {
        "agent_speaker": speaker if 0 < len(speaker) <= 24 else "",
        "call_type_reason": _clip(out.call_type_reason, MAX_CALL_TYPE_REASON_CHARS),
        "did_well": did_well[:MAX_BULLETS],
        "improve": improve[:MAX_BULLETS],
        "objections": objections[:MAX_OBJECTIONS],
    }


async def store_audit(
    session: AsyncSession,
    *,
    call_id: uuid.UUID,
    plan: AuditPlan,
    out: QuickAuditOut,
) -> CallAudit:
    """Score the model's outcomes in code and replace the call's stored audit."""
    by_item: dict[uuid.UUID, AuditItemResult] = {}
    for result in out.items:
        item_id = plan.refs.get(str(result.item_id).strip().upper())
        if item_id is not None and item_id not in by_item:
            by_item[item_id] = result

    specs = [
        scoring.ItemSpec(
            id=item.id,
            weight=item.weight,
            severity=item.severity,
            scoring=item.scoring,
            auditable=item.auditable,
            scored=item.scored,
        )
        for item in plan.items
    ]
    summary = scoring.score(
        specs, {item_id: result.outcome for item_id, result in by_item.items()}
    )

    # Rebuild, never patch: one audit per call, and a re-run replaces it wholesale.
    await session.execute(delete(CallAudit).where(CallAudit.call_id == call_id))
    await session.flush()
    audit = CallAudit(
        call_id=call_id,
        scorecard_id=plan.scorecard_id,
        score_pct=summary.score_pct,
        points_awarded=summary.points_awarded,
        points_possible=summary.points_possible,
        hrd_total=summary.hrd_total,
        hrd_failed=summary.hrd_failed,
        pass_threshold=plan.pass_threshold,
        executive_summary=_clip(out.executive_summary, MAX_SUMMARY_CHARS) or None,
        call_outcome=_clip(out.call_outcome, MAX_OUTCOME_CHARS) or None,
        call_type=pin_call_type(plan.call_types, out.call_type),
        feedback=build_feedback(out),
    )
    session.add(audit)
    await session.flush()

    by_id = {item.id: item for item in plan.items}
    flagged = False
    for item_score in summary.items:
        item = by_id[item_score.item_id]
        found = by_item.get(item_score.item_id)
        quote: str | None = None
        offset: float | None = None
        end: float | None = None
        verified: bool | None = None
        category: str | None = None
        review = False
        review_reason: str | None = None
        reason: str | None
        if not item.auditable:
            reason = NON_AUDITABLE_REASON
        elif found is None:
            reason = NO_RESULT_REASON
        else:
            quote = _quote(found.evidence_quote)
            offset = found.evidence_offset_sec
            end = found.evidence_end_sec
            verified = found.quote_verified if quote else None
            reason = _clip(found.reason, MAX_REASON_CHARS) or None
            category = _reason_category(item, item_score.outcome, found.reason_category)
            review = bool(found.needs_review)
            review_reason = (
                _clip(found.review_reason, MAX_REASON_CHARS) or None if review else None
            )
        flagged = flagged or review
        session.add(
            CallAuditItem(
                audit_id=audit.id,
                scorecard_item_id=item_score.item_id,
                outcome=item_score.outcome,
                awarded=item_score.awarded,
                possible=item_score.possible,
                evidence_quote=quote,
                evidence_offset_sec=offset,
                evidence_end_sec=end,
                quote_verified=verified,
                reason=reason,
                reason_category=category,
                needs_review=review,
                review_reason=review_reason,
            )
        )
    audit.needs_review = flagged
    await session.flush()
    return audit
