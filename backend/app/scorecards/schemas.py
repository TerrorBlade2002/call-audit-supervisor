"""API models for scorecards, stored audits, the dashboard and insights."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Severity = Literal["HRD", "MRD", "LRD"]
ScoringType = Literal["OBJECTIVE", "SUBJECTIVE"]

MAX_ITEMS = 80
MAX_METRICS = 12
MAX_REASONS = 12
MAX_REASON_LABEL_CHARS = 80


# ── scorecard builder ───────────────────────────────────────────────────────────────────────
class ScorecardItemIn(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    weight: float = Field(gt=0, le=1000)
    severity: Severity = "LRD"  # an item nobody marked is low risk
    scoring: ScoringType = "OBJECTIVE"
    auditable: bool = True
    scored: bool = True  # False = monitor only: judged and shown, never scored
    guidance: str | None = Field(default=None, max_length=4000)

    @field_validator("text")
    @classmethod
    def _text_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("item text cannot be blank")
        return value.strip()

    @field_validator("severity", "scoring", mode="before")
    @classmethod
    def _upper(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) else value


class MetricIn(BaseModel):
    """A tracked metric: an outcome recorded on every call, never scored."""

    text: str = Field(min_length=1, max_length=200)  # its name, e.g. "Right party reached"
    # What counts as achieved, and when the metric does not apply to a call.
    guidance: str | None = Field(default=None, max_length=4000)
    # The reasons the AI picks from when it was not achieved. "Other" is always available.
    reasons: list[str] = Field(default_factory=list, max_length=MAX_REASONS * 2)

    @field_validator("text")
    @classmethod
    def _text_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("a tracked metric needs a name")
        return " ".join(value.split())

    @field_validator("reasons")
    @classmethod
    def _tidy_reasons(cls, value: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for raw in value:
            reason = " ".join(str(raw).split())[:MAX_REASON_LABEL_CHARS]
            key = reason.casefold()
            if not reason or key == "other" or key in seen:
                continue
            seen.add(key)
            out.append(reason)
        if len(out) > MAX_REASONS:
            raise ValueError(f"a tracked metric can have at most {MAX_REASONS} reasons")
        return out


MAX_CALL_TYPES = 12
NOT_CLASSIFIED_NAMES = {"not classified", "other", "none", "unclassified"}


class CallTypeIn(BaseModel):
    """One way a call can be categorised (Right party, Third party, ...)."""

    name: str = Field(min_length=1, max_length=60)
    # What the AI goes by when it decides whether a call is this type.
    description: str = Field(default="", max_length=600)

    @field_validator("name")
    @classmethod
    def _name_ok(cls, value: str) -> str:
        name = " ".join(value.split())
        if not name:
            raise ValueError("a call type needs a name")
        if name.casefold() in NOT_CLASSIFIED_NAMES:
            raise ValueError(
                f'"{name}" is reserved: calls that fit no type are shown as "Not classified"'
            )
        return name

    @field_validator("description")
    @classmethod
    def _tidy(cls, value: str) -> str:
        return " ".join(value.split())


class ScorecardIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    pass_threshold: int = Field(default=70, ge=0, le=100)
    # What the process is, in plain words. The AI reads it next to the items.
    process_brief: str | None = Field(default=None, max_length=6000)
    items: list[ScorecardItemIn] = Field(min_length=1, max_length=MAX_ITEMS)
    metrics: list[MetricIn] = Field(default_factory=list, max_length=MAX_METRICS)
    # None = not sent: a new scorecard gets the default call types, an edited one keeps its
    # own. [] = this process does not classify calls.
    call_types: list[CallTypeIn] | None = Field(default=None, max_length=MAX_CALL_TYPES)
    # None = "decide for me": the portfolio's first scorecard is switched on automatically.
    in_use: bool | None = None

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("name cannot be blank")
        return value.strip()

    @field_validator("metrics")
    @classmethod
    def _metric_names_differ(cls, value: list[MetricIn]) -> list[MetricIn]:
        names = [m.text.casefold() for m in value]
        if len(set(names)) != len(names):
            raise ValueError("two tracked metrics have the same name")
        return value

    @field_validator("call_types")
    @classmethod
    def _call_type_names_differ(cls, value: list[CallTypeIn] | None) -> list[CallTypeIn] | None:
        names = [c.name.casefold() for c in value or []]
        if len(set(names)) != len(names):
            raise ValueError("two call types have the same name")
        return value


class InUseIn(BaseModel):
    on: bool


class ScorecardItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    text: str
    weight: float
    severity: str
    scoring: str
    auditable: bool
    scored: bool = True
    guidance: str | None = None


class MetricOut(BaseModel):
    id: uuid.UUID | None = None
    text: str
    guidance: str | None = None
    reasons: list[str] = Field(default_factory=list)


class CallTypeOut(BaseModel):
    name: str
    description: str = ""


class ScorecardOut(BaseModel):
    id: uuid.UUID
    family_id: uuid.UUID
    name: str
    version: int
    in_use: bool
    pass_threshold: int
    item_count: int
    total_weight: float
    hrd_count: int
    monitor_count: int = 0  # items judged but not scored
    metric_count: int = 0  # tracked metrics (never scored)
    process_brief: str | None = None
    used: bool  # a call has been scored with this version → the next edit creates a new version
    created_at: datetime
    updated_at: datetime


class ScorecardDetailOut(ScorecardOut):
    items: list[ScorecardItemOut]
    metrics: list[MetricOut] = Field(default_factory=list)
    call_types: list[CallTypeOut] = Field(default_factory=list)


class TemplateItemOut(BaseModel):
    text: str
    weight: float
    severity: str
    scoring: str
    auditable: bool
    scored: bool = True
    guidance: str | None = None


class TemplateOut(BaseModel):
    key: str
    name: str
    group: str = ""  # "Collections", "General": how the picker groups templates
    pass_threshold: int
    process_brief: str | None = None
    items: list[TemplateItemOut]
    metrics: list[MetricOut] = Field(default_factory=list)
    call_types: list[CallTypeOut] = Field(default_factory=list)


# ── stored audits / dashboard ───────────────────────────────────────────────────────────────
class AuditRowOut(BaseModel):
    call_id: uuid.UUID
    agent_id: uuid.UUID
    agent_name: str | None = None
    original_filename: str | None = None
    uploaded_at: datetime
    audited_at: datetime
    duration_sec: int | None = None
    option: str | None = None
    report_id: uuid.UUID | None = None  # the detailed report, when the option produced one
    media_purged: bool = False  # recording + transcript removed by retention
    scorecard_name: str | None = None
    scorecard_version: int | None = None
    score_pct: float | None = None  # None = nothing could be scored
    passed: bool | None = None
    pass_threshold: int
    points_awarded: float
    points_possible: float
    hrd_total: int
    hrd_failed: int
    hrd_fail_pct: float | None = None
    call_outcome: str | None = None
    executive_summary: str | None = None
    objection_count: int = 0
    call_type: str | None = None  # None = fitted none of the process's call types
    # The AI flagged at least one item for a person to confirm.
    needs_review: bool = False


class ImproveOut(BaseModel):
    issue: str
    instead: str = ""


class ObjectionRowOut(BaseModel):
    objection: str
    category: str = ""
    handling: str  # WELL | PARTIAL | FAILED
    agent_did: str = ""
    missing: str = ""
    rebuttal: str = ""
    # Where in the recording it was raised and answered (None on older audits).
    start_sec: float | None = None
    end_sec: float | None = None


class AuditItemOut(BaseModel):
    id: uuid.UUID
    text: str
    weight: float
    severity: str
    scoring: str
    auditable: bool
    scored: bool = True  # False = monitor only
    outcome: str  # YES | NO | PARTIAL | NA | NON_AUDITABLE
    awarded: float
    possible: float
    evidence_quote: str | None = None
    evidence_offset_sec: float | None = None
    evidence_end_sec: float | None = None
    quote_verified: bool | None = None  # False: not word for word in the transcript
    reason: str | None = None
    # The evidence stayed genuinely unclear: the outcome stands, a person should
    # confirm it. review_reason says what is unclear.
    needs_review: bool = False
    review_reason: str | None = None


class AuditMetricOut(BaseModel):
    """One tracked metric on one call. Never part of the score."""

    id: uuid.UUID
    text: str
    outcome: str  # YES (achieved) | NO (not achieved) | NA | NON_AUDITABLE
    reason_category: str | None = None  # which of the metric's reasons, when not achieved
    reason: str | None = None  # one sentence on what happened on this call
    evidence_quote: str | None = None
    evidence_offset_sec: float | None = None
    evidence_end_sec: float | None = None
    quote_verified: bool | None = None


class AuditDetailOut(AuditRowOut):
    call_type_reason: str | None = None  # what on the call decided its call type
    did_well: list[str] = Field(default_factory=list)
    improve: list[ImproveOut] = Field(default_factory=list)
    objections: list[ObjectionRowOut] = Field(default_factory=list)
    items: list[AuditItemOut] = Field(default_factory=list)
    # Empty for a viewer who may not see insights (an agent opening their own audit).
    metrics: list[AuditMetricOut] = Field(default_factory=list)


class KpiOut(BaseModel):
    calls: int
    scored: int
    avg_score: float | None = None
    passed: int
    pass_rate: float | None = None
    hrd_failed_calls: int
    hrd_failed_items: int
    hrd_total_items: int
    hrd_fail_pct: float | None = None


class AgentKpiOut(KpiOut):
    agent_id: uuid.UUID | None = None
    agent_name: str | None = None


class TrendPointOut(KpiOut):
    day: datetime


class CallTypeCountOut(BaseModel):
    name: str | None = None  # None = the calls that fitted no call type
    description: str | None = None
    count: int
    configured: bool  # one of the process's current call types (shown even at zero)


class AuditStatsOut(KpiOut):
    agents: list[AgentKpiOut] = Field(default_factory=list)
    trend: list[TrendPointOut] = Field(default_factory=list)
    # Every call in scope by call type. Ignores the call-type filter, so it always shows
    # the whole split (and which part of it the table is narrowed to).
    call_types: list[CallTypeCountOut] = Field(default_factory=list)


# ── insights ────────────────────────────────────────────────────────────────────────────────
class MissedItemOut(BaseModel):
    text: str
    severity: str
    monitor_only: bool = False
    no: int
    partial: int
    scored: int
    miss_rate: float | None = None
    weight: float | None = None
    # How far the average score would rise if the item were met on every call.
    score_gain: float | None = None


class ObjectionStatOut(BaseModel):
    category: str
    count: int
    well: int
    partial: int
    failed: int
    example: str = ""
    rebuttal: str = ""


class OutcomeStatOut(BaseModel):
    outcome: str
    count: int


class MetricExampleOut(BaseModel):
    call_id: uuid.UUID
    original_filename: str | None = None
    agent_name: str | None = None
    uploaded_at: datetime
    detail: str = ""  # what happened on that call, in one sentence


class MetricReasonOut(BaseModel):
    reason: str
    count: int
    examples: list[MetricExampleOut] = Field(default_factory=list)


class MetricReasonCountOut(BaseModel):
    reason: str
    count: int


class MetricAgentOut(BaseModel):
    agent_name: str | None = None
    applied: int
    achieved: int
    rate: float | None = None
    reasons: list[MetricReasonCountOut] = Field(default_factory=list)  # this agent's main ones


class MetricStatOut(BaseModel):
    """A tracked metric across the calls in scope: its rate, and why it was missed."""

    text: str
    guidance: str | None = None
    applied: int  # calls the metric applied to (achieved + missed)
    achieved: int
    missed: int
    not_applicable: int
    rate: float | None = None  # achieved as a share of applied
    reasons: list[MetricReasonOut] = Field(default_factory=list)
    agents: list[MetricAgentOut] = Field(default_factory=list)


class InsightsOut(BaseModel):
    stats: AuditStatsOut
    metrics: list[MetricStatOut] = Field(default_factory=list)
    missed_items: list[MissedItemOut] = Field(default_factory=list)
    objections: list[ObjectionStatOut] = Field(default_factory=list)
    coaching: list[ImproveOut] = Field(default_factory=list)
    outcomes: list[OutcomeStatOut] = Field(default_factory=list)
    calls_considered: int = 0  # audits read for the objection / coaching panels
    calls_total: int = 0  # audits matching the filter


class ObjectionLogRowOut(BaseModel):
    """One objection raised on an audited call, with how it was handled."""

    call_id: uuid.UUID
    original_filename: str | None = None
    agent_name: str | None = None
    uploaded_at: datetime
    score_pct: float | None = None
    category: str = ""
    objection: str
    handling: str  # WELL | PARTIAL | FAILED
    agent_did: str = ""
    missing: str = ""
    rebuttal: str = ""


# ── re-applying the scorecard to calls already processed ───────────────────────────────────
class ReapplyIn(BaseModel):
    dry_run: bool = True  # True = only count what would happen
    include_unaudited: bool = True  # also audit calls that never had a QA audit
    days: int | None = Field(default=None, ge=1, le=3650)
    date_from: str | None = None
    date_to: str | None = None
    tz_offset: int = 0
    agent_id: uuid.UUID | None = None
    result: str | None = None
    q: str | None = Field(default=None, max_length=200)
    call_type: str | None = Field(default=None, max_length=80)


class ReapplyOut(BaseModel):
    scorecard_name: str
    scorecard_version: int
    dry_run: bool
    total: int  # calls looked at
    current: int  # already scored with this version: nothing to do
    rescored: int  # recalculated from the stored outcomes: instant, no AI
    queued: int  # the AI has to judge again (new or reworded items)
    # Of ``queued``: the AI is asked only about the new or changed entries, and every other
    # stored answer (and so the score, unless a scored item changed) is kept.
    queued_partial: int = 0
    unaudited: int  # never audited; the AI audits them now
    unavailable: int  # needs the AI, but the recording and transcript are gone
    busy: int  # still processing; left alone


class AskTurn(BaseModel):
    role: Literal["user", "assistant"]
    text: str = Field(max_length=4000)


class AskIn(BaseModel):
    question: str = Field(min_length=2, max_length=600)
    days: int | None = Field(default=None, ge=1, le=3650)
    date_from: str | None = None
    date_to: str | None = None
    tz_offset: int = 0
    agent_id: uuid.UUID | None = None
    history: list[AskTurn] = Field(default_factory=list, max_length=12)


class AskOut(BaseModel):
    answer: str
    calls_considered: int
    calls_total: int
    scope: str
    ai: bool  # False = the keyless demo answer
