"""SQLAlchemy ORM models — the §9 data model.

Conventions:
  * UUID primary keys (server-generated via ``gen_random_uuid()``).
  * ``timezone=True`` timestamps, server-default now().
  * The ``jobs`` table doubles as the durable queue + workflow state (§8).
"""

from __future__ import annotations

import enum
import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


def _pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


# ─────────────────────────────────────────────────────────────── identity / RBAC ──


class User(Base):
    __tablename__ = "users"
    id: Mapped[uuid.UUID] = _pk()
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    password_hash: Mapped[str | None] = mapped_column(String(255))  # pbkdf2; null = no password
    created_at: Mapped[datetime] = _created_at()


class Role(Base):
    __tablename__ = "roles"
    id: Mapped[uuid.UUID] = _pk()
    name: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)  # ADMIN/...


class OrgMember(Base):
    """Org-wide role grant (ADMIN). Scopes a role to a user across the whole org.

    Distinct from ``portfolio_members`` (portfolio-scoped). The authorization resolver
    consults org grants first: an ADMIN here is allowed everything, everywhere (§2).
    """

    __tablename__ = "org_members"
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    role_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("roles.id"), primary_key=True)


class Portfolio(Base):
    __tablename__ = "portfolios"
    id: Mapped[uuid.UUID] = _pk()
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    # PII redaction level for this portfolio: OFF | TRANSCRIPT | TRANSCRIPT_AND_RECORDING.
    # Admin-set, and read live when a call is processed (never snapshotted onto the call), so
    # changing it governs every call processed from that point on. Defaults to OFF: redaction
    # is an explicit per-client decision rather than something that switches itself on.
    pii_mode: Mapped[str] = mapped_column(
        String(32), nullable=False, default="OFF", server_default="OFF"
    )
    # Which speech-to-text model transcribes this portfolio's calls: "assemblyai-stt-3-7",
    # "universal-2", or "none" (no transcript; the AI audits straight from the recording).
    # Admin-set and read live when a call is submitted, like pii_mode. See app/processing.py.
    transcription_model: Mapped[str] = mapped_column(
        String(32), nullable=False, default="assemblyai-stt-3-7",
        server_default="assemblyai-stt-3-7",
    )
    # Which Gemini model runs every AI step for this portfolio (audits, reports, Ask AI).
    ai_model: Mapped[str] = mapped_column(
        String(64), nullable=False, default="gemini-helium", server_default="gemini-helium",
    )
    # The model's intelligence for the audit and report steps: its thinking level, MINIMAL /
    # LOW / MEDIUM / HIGH / XHIGH. Not every model accepts every level; see app/processing.py.
    thinking_level: Mapped[str] = mapped_column(
        String(16), nullable=False, default="MEDIUM", server_default="MEDIUM"
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = _created_at()


class PortfolioMember(Base):
    """Scopes a role to a (user, portfolio). The RBAC join table."""

    __tablename__ = "portfolio_members"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    portfolio_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("portfolios.id", ondelete="CASCADE"), primary_key=True
    )
    role_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("roles.id"), nullable=False)


class Agent(Base):
    __tablename__ = "agents"
    id: Mapped[uuid.UUID] = _pk()
    portfolio_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("portfolios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    external_ref: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = _created_at()


# ──────────────────────────────────────────────────────────── KB / checklists ──


class Document(Base):
    """Knowledge-base document (retained; not subject to 30-day lifecycle)."""

    __tablename__ = "documents"
    id: Mapped[uuid.UUID] = _pk()
    portfolio_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("portfolios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    r2_uri: Mapped[str] = mapped_column(Text, nullable=False)
    filename: Mapped[str | None] = mapped_column(String(400))  # original name, for display
    page_count: Mapped[int | None] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    # Plaintext of the built-in starter documents (seed:// keys) only; uploaded documents
    # are attached to the AI as their original files and leave this null.
    text: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()


class Checklist(Base):
    __tablename__ = "checklists"
    id: Mapped[uuid.UUID] = _pk()
    portfolio_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("portfolios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Groups all versions of one logical checklist (the `version` field distinguishes them).
    family_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # status: draft | active | archived (archived = superseded by a newer version)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="draft")
    created_at: Mapped[datetime] = _created_at()
    # Python-side default/onupdate so the value is populated in-process (avoids an async
    # lazy-load on a server-onupdate column that's expired right after flush).
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    items: Mapped[list[ChecklistItem]] = relationship(
        back_populates="checklist", cascade="all, delete-orphan"
    )


class ChecklistItem(Base):
    __tablename__ = "checklist_items"
    id: Mapped[uuid.UUID] = _pk()
    checklist_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("checklists.id", ondelete="CASCADE"), nullable=False, index=True
    )
    section: Mapped[str] = mapped_column(String(200), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    # answer_type: PASS_FAIL / PASS_FAIL_NA / TEXT
    answer_type: Mapped[str] = mapped_column(String(20), nullable=False)
    is_subjective: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # risk: NORMAL / ELEVATED / CRITICAL
    risk: Mapped[str] = mapped_column(String(20), nullable=False, default="NORMAL")
    guidance: Mapped[str | None] = mapped_column(Text)
    rubric_slice: Mapped[str | None] = mapped_column(Text)  # distilled per §7.2
    # Display answer options for this item (e.g. ["Yes","No","NA"], a scale, or []=free text).
    # The engine still normalizes to PASS/FAIL/NA; these are the verbatim labels shown.
    options: Mapped[list[str] | None] = mapped_column(JSONB)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    checklist: Mapped[Checklist] = relationship(back_populates="items")


class RubricVersion(Base):
    __tablename__ = "rubric_versions"
    id: Mapped[uuid.UUID] = _pk()
    checklist_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("checklists.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    kb_sha256: Mapped[str | None] = mapped_column(String(64))  # change-detection (§7.2)
    distilled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# ──────────────────────────────────────────────────────── calls / jobs / queue ──


class JobState(enum.StrEnum):
    PENDING_TRANSCRIPTION = "PENDING_TRANSCRIPTION"
    AWAITING_TRANSCRIPT = "AWAITING_TRANSCRIPT"  # parked; only webhook/reconciler advances
    PENDING_JUDGE = "PENDING_JUDGE"
    # A finished call queued for the QA audit alone: the scorecard is re-applied to the
    # stored transcript and recording. No re-upload, no re-transcription, no reports.
    PENDING_AUDIT = "PENDING_AUDIT"
    DONE = "DONE"
    FAILED = "FAILED"


# Claimable by the worker loop. AWAITING_TRANSCRIPT is intentionally excluded (§8.1).
CLAIMABLE_STATES: tuple[str, ...] = (
    JobState.PENDING_TRANSCRIPTION.value,
    JobState.PENDING_JUDGE.value,
    JobState.PENDING_AUDIT.value,
)


class Call(Base):
    __tablename__ = "calls"
    id: Mapped[uuid.UUID] = _pk()
    agent_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), nullable=False, index=True
    )
    portfolio_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("portfolios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    r2_audio_uri: Mapped[str] = mapped_column(Text, nullable=False)
    # The uploader's original file name (e.g. "AGT-1042_2026-07-28.mp3"). The R2 key is a random
    # UUID for collision-safety, so this is the ONLY link back to the file the user uploaded —
    # it's what the dashboard and the downloadable reports show. NULL for calls registered
    # before this column existed (the name was never captured, so it can't be backfilled).
    original_filename: Mapped[str | None] = mapped_column(String(400))
    r2_transcript_uri: Mapped[str | None] = mapped_column(Text)
    duration_sec: Mapped[int | None] = mapped_column(Integer)
    batch_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    # Processing OPTION chosen at upload (FULL/RAW_ONLY/FEEDBACK_IDEAL/CHECKLIST_ONLY) and the
    # checklist + KB docs selected for it. checklist_id null = the portfolio's default checklist;
    # kb_doc_ids null = all of the portfolio's KB docs (the default set).
    option: Mapped[str] = mapped_column(
        String(20), nullable=False, default="FULL", server_default="FULL"
    )
    checklist_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("checklists.id"))
    kb_doc_ids: Mapped[list[Any] | None] = mapped_column(JSONB)
    # Auditor override of the agent name (durable: survives report re-processing, unlike the
    # auto-extracted reports.agent_name which is rebuilt on re-judge). NULL = use the auto value.
    agent_name_override: Mapped[str | None] = mapped_column(String(200))
    # Set by the retention sweep once this call's recording + transcript objects are deleted.
    # The call row itself (and its reports, scores and audit) is KEPT: results outlive the
    # media. Non-null therefore means "audio and transcript are gone; do not offer them".
    media_purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # What actually processed this call, recorded when it happened (the portfolio settings
    # can change afterwards). transcription_model: the speech model the provider reports it
    # used, or "none" when the call was audited from the recording alone. NULL = processed
    # before this was recorded. ai_model / thinking_level: the Gemini model and thinking level
    # of the most recent AI pass.
    transcription_model: Mapped[str | None] = mapped_column(String(32))
    ai_model: Mapped[str | None] = mapped_column(String(64))
    thinking_level: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = _created_at()


class Job(Base):
    """Durable queue row + workflow state machine (§8). One job per call."""

    __tablename__ = "jobs"
    id: Mapped[uuid.UUID] = _pk()
    call_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("calls.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    portfolio_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("portfolios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    state: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    # server_default so raw-SQL inserts (queue.enqueue) don't have to set these.
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default=text("5")
    )
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    locked_by: Mapped[str | None] = mapped_column(String(100))
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    transcript_id: Mapped[str | None] = mapped_column(String(100), index=True)  # AAI idempotency
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class JobError(Base):
    """Full failure record for a job step — the traceback for debugging.

    ``jobs.last_error`` keeps only the short human reason; this table keeps one row per
    failed attempt with the stage, exception class, message, and complete traceback so
    failures are queryable without scraping worker logs. Cascade-deleted with the call/job.
    """

    __tablename__ = "job_errors"
    id: Mapped[uuid.UUID] = _pk()
    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    call_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("calls.id", ondelete="CASCADE"), nullable=False, index=True
    )
    portfolio_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("portfolios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    stage: Mapped[str] = mapped_column(String(32), nullable=False)  # JobState at failure
    attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    fatal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error_class: Mapped[str] = mapped_column(String(150), nullable=False)
    message: Mapped[str | None] = mapped_column(Text)
    traceback: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()


# ───────────────────────────────────────────────────────────────── reports ──


class Report(Base):
    __tablename__ = "reports"
    id: Mapped[uuid.UUID] = _pk()
    call_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("calls.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    # Nullable: feedback-only (FEEDBACK_IDEAL) reports have no checklist.
    checklist_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("checklists.id"))
    # The OPTION that produced this report — drives which merged-template sections render.
    option: Mapped[str | None] = mapped_column(String(20))
    model_passes: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # raw model output snapshot
    agent_name: Mapped[str | None] = mapped_column(String(200))  # extracted from the transcript
    flagged_for_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    flag_reason: Mapped[str | None] = mapped_column(Text)
    # narrative: lazy (§7.4); null until generated on report open
    narrative: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _created_at()

    items: Mapped[list[ReportItem]] = relationship(
        back_populates="report", cascade="all, delete-orphan"
    )


class ReportItem(Base):
    __tablename__ = "report_items"
    id: Mapped[uuid.UUID] = _pk()
    report_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("reports.id", ondelete="CASCADE"), nullable=False, index=True
    )
    checklist_item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("checklist_items.id"), nullable=False
    )
    answer: Mapped[str | None] = mapped_column(String(20))  # normalized PASS/FAIL/NA
    # verbatim model answer — usually a short option (Yes/Strong/…) but can be a full
    # sentence for subjective items, so Text (a fixed varchar truncates → judge INSERT fails).
    raw_answer: Mapped[str | None] = mapped_column(Text)
    confidence: Mapped[float | None] = mapped_column(Float)
    evidence_quote: Mapped[str | None] = mapped_column(Text)
    evidence_offset_sec: Mapped[float | None] = mapped_column(Float)
    comment: Mapped[str | None] = mapped_column(Text)
    decided_by: Mapped[str | None] = mapped_column(String(40))  # tier name / "human"
    needs_human_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    user_note: Mapped[str | None] = mapped_column(Text)

    report: Mapped[Report] = relationship(back_populates="items")


class Objection(Base):
    __tablename__ = "objections"
    id: Mapped[uuid.UUID] = _pk()
    report_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("reports.id", ondelete="CASCADE"), nullable=False, index=True
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str | None] = mapped_column(String(100))
    cleared: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class Verification(Base):
    __tablename__ = "verifications"
    id: Mapped[uuid.UUID] = _pk()
    report_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("reports.id", ondelete="CASCADE"), nullable=False, index=True
    )
    verifier_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    judgement: Mapped[str] = mapped_column(String(20), nullable=False)  # CORRECT/WRONG/CANT_SAY
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    __table_args__ = (
        CheckConstraint(
            "judgement IN ('CORRECT','WRONG','CANT_SAY')", name="ck_verification_judgement"
        ),
    )


class RouterOverride(Base):
    """Learned force-escalation per checklist item (§16.3)."""

    __tablename__ = "router_overrides"
    checklist_item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("checklist_items.id", ondelete="CASCADE"), primary_key=True
    )
    reason: Mapped[str | None] = mapped_column(Text)
    computed_at: Mapped[datetime] = _created_at()


class DailyUsage(Base):
    """Per-portfolio, per-day submission counter for the daily cap (§8.6)."""

    __tablename__ = "daily_usage"
    portfolio_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("portfolios.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    calls_submitted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[uuid.UUID] = _pk()
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    entity: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    ts: Mapped[datetime] = _created_at()
    meta: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class AgentPrompt(Base):
    """A super-admin-authored prompt body for a judge agent (feedback/checklist/ideal/merged).

    The agent's system instruction = this body (when in_use) + the code-owned output directive +
    impartiality clause. A partial unique index enforces AT MOST ONE in_use row per agent, so
    activation is race-safe. No in_use row → the agent falls back to its hard-coded default body.
    """

    __tablename__ = "agent_prompts"
    id: Mapped[uuid.UUID] = _pk()
    agent: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    # Binding scope: a prompt is bound to a folder (agent_id), a whole portfolio (agent_id NULL),
    # or globally (both NULL). Resolution is most-specific-first (see app/judge/scope.py).
    portfolio_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("portfolios.id", ondelete="CASCADE")
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)  # markdown prompt body
    in_use: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index(
            "uq_agent_prompt_inuse", "portfolio_id", "agent_id", "agent", unique=True,
            postgresql_where=text("in_use"), postgresql_nulls_not_distinct=True,
        ),
    )


class ReportTemplate(Base):
    """A super-admin-authored HTML report layout (logic-less template), bound per (portfolio,
    folder). The report is rendered deterministically from the structured report data using the
    in_use template for the call's (portfolio, folder); falls back to the built-in renderer when
    none. Same scope + single-in_use semantics as AgentPrompt.
    """

    __tablename__ = "report_templates"
    id: Mapped[uuid.UUID] = _pk()
    portfolio_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("portfolios.id", ondelete="CASCADE")
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)  # the HTML template body
    in_use: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index(
            "uq_report_template_inuse", "portfolio_id", "agent_id", unique=True,
            postgresql_where=text("in_use"), postgresql_nulls_not_distinct=True,
        ),
    )


class OutputSchema(Base):
    """A super-admin-authored Structured-Output JSON schema for a judge stage, bound per
    (portfolio, folder). Used as Gemini's response schema so the model output is deterministic
    and shaped by the admin; the system still extracts the operational core (verdicts/objections/
    feedback), validated at upload. No in_use row → the stage uses its built-in Pydantic schema.
    """

    __tablename__ = "output_schemas"
    id: Mapped[uuid.UUID] = _pk()
    agent: Mapped[str] = mapped_column(String(20), nullable=False, index=True)  # judge stage
    portfolio_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("portfolios.id", ondelete="CASCADE")
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    content: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)  # the JSON schema
    in_use: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index(
            "uq_output_schema_inuse", "portfolio_id", "agent_id", "agent", unique=True,
            postgresql_where=text("in_use"), postgresql_nulls_not_distinct=True,
        ),
    )


# ─────────────────────────────────────────────── QA scorecards + quick audits ──


# ``text("true")`` as a constant: ScorecardItem has a column called ``text``, which shadows
# the SQLAlchemy helper inside that class body.
_SQL_TRUE = text("true")


class Scorecard(Base):
    """A short, weighted QA scorecard for one process (portfolio).

    Deliberately separate from ``checklists``: the detailed checklist answers "what happened,
    item by item, in depth"; the scorecard answers "what is this call's score" and is tied to
    agent incentives. Keeping them in different tables means nothing in the checklist flows
    (pickers, exports, default selection) can accidentally pick up a scorecard.

    Versioned exactly like a checklist: once a version has scored a call it is immutable, and
    editing it publishes a new version, so a stored score always points at the items and
    weights it was actually computed from.
    """

    __tablename__ = "scorecards"
    id: Mapped[uuid.UUID] = _pk()
    portfolio_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("portfolios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    family_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # active | archived (superseded by a newer version) | deleted (soft; history stays intact)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    # The one scorecard new calls in this portfolio are scored against.
    in_use: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # A call at or above this percentage is a pass (shown green).
    pass_threshold: Mapped[int] = mapped_column(
        Integer, nullable=False, default=70, server_default=text("70")
    )
    # Plain-language notes about the process, read by the AI next to the items: what
    # the calls are, the terms used, any rule particular to this process. This is what
    # lets a new kind of process be audited without a code change.
    process_brief: Mapped[str | None] = mapped_column(Text)
    # The call types this process sorts calls into, [{name, description}], in display
    # order. The AI puts every audited call in exactly one (or none, when none fits).
    # NULL = saved before call types existed: the default list applies.
    call_types: Mapped[list[dict[str, str]] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    items: Mapped[list[ScorecardItem]] = relationship(
        back_populates="scorecard", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index(
            "uq_scorecard_inuse", "portfolio_id", unique=True, postgresql_where=text("in_use")
        ),
    )


class ScorecardItem(Base):
    __tablename__ = "scorecard_items"
    id: Mapped[uuid.UUID] = _pk()
    scorecard_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scorecards.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    weight: Mapped[float] = mapped_column(Float, nullable=False, default=5)  # points available
    # HRD (high-risk defect) | MRD (medium) | LRD (low). Unmarked = LRD.
    severity: Mapped[str] = mapped_column(String(8), nullable=False, default="LRD")
    # OBJECTIVE = all or nothing; SUBJECTIVE = partial marks allowed
    scoring: Mapped[str] = mapped_column(String(12), nullable=False, default="OBJECTIVE")
    # False = cannot be judged from a recording at all (CRM notes, dispositions). Never sent to
    # the model and never counted; shown as "Non-auditable" so a human knows to check it.
    auditable: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=_SQL_TRUE
    )
    # False = "monitor only": the AI still judges the item and the result is shown and
    # counted in insights, but it never moves the score, the HRD count or pass/fail.
    scored: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=_SQL_TRUE
    )
    guidance: Mapped[str | None] = mapped_column(Text)
    # ITEM = a scorecard line. METRIC = a tracked metric: an outcome the AI records on every
    # call (did it happen: yes / no / did not apply) together with the reason when it did
    # not. A metric is never scored and never touches the HRD count or pass/fail; it exists
    # so managers can see a rate and what is driving it. Stored in this table so it gets
    # the same versioning, re-apply and storage as an item.
    kind: Mapped[str] = mapped_column(
        String(8), nullable=False, default="ITEM", server_default="ITEM"
    )
    # Metrics only: the reasons the AI chooses from when the answer is "no" (list of str).
    # A fixed list is what makes "why" countable across calls.
    reasons: Mapped[list[str] | None] = mapped_column(JSONB)

    scorecard: Mapped[Scorecard] = relationship(back_populates="items")


class CallAudit(Base):
    """The short audit of one call: unified score, HRD failures, summary and quick feedback.

    One row per call (rebuilt on a re-run). Survives the 30-day media purge: the recording
    and transcript age out, the result does not.
    """

    __tablename__ = "call_audits"
    id: Mapped[uuid.UUID] = _pk()
    call_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("calls.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    # DEFERRED (checked at commit, not per statement). Deleting a portfolio cascades to its
    # scorecards AND, through its calls, to these audit rows. Postgres runs those cascades in
    # trigger-name order, so an immediate check here passes or fails depending on object ids.
    # Deferring it makes the portfolio delete reliable, while a scorecard that still has
    # audits can still never be hard-deleted on its own (that commit fails).
    scorecard_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scorecards.id", deferrable=True, initially="DEFERRED"),
        nullable=False,
        index=True,
    )
    # NULL when nothing on the scorecard could be scored (e.g. the call dropped at hello).
    # Such a call is "not scored", which is different from scoring zero.
    score_pct: Mapped[float | None] = mapped_column(Float)
    points_awarded: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    points_possible: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    hrd_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    hrd_failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Threshold in force when the call was scored, so later edits do not rewrite history.
    pass_threshold: Mapped[int] = mapped_column(Integer, nullable=False, default=70)
    executive_summary: Mapped[str | None] = mapped_column(Text)
    call_outcome: Mapped[str | None] = mapped_column(String(160))
    # One of the scorecard's call types, exactly as named there; NULL = none fitted.
    call_type: Mapped[str | None] = mapped_column(String(80), index=True)
    # {did_well: [str], improve: [{issue, instead}],
    #  objections: [{objection, category, handling, agent_did, missing, rebuttal}]}
    feedback: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # True when the AI flagged at least one item as needing a human to confirm it.
    needs_review: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = _created_at()

    items: Mapped[list[CallAuditItem]] = relationship(
        back_populates="audit", cascade="all, delete-orphan"
    )


class CallAuditItem(Base):
    __tablename__ = "call_audit_items"
    id: Mapped[uuid.UUID] = _pk()
    audit_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("call_audits.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # DEFERRED for the same reason as CallAudit.scorecard_id.
    scorecard_item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scorecard_items.id", deferrable=True, initially="DEFERRED"),
        nullable=False,
        index=True,
    )
    # YES | NO | PARTIAL | NA | NON_AUDITABLE
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    awarded: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    # Points this item contributed to the denominator (0 when NA / non-auditable).
    possible: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    evidence_quote: Mapped[str | None] = mapped_column(Text)
    # Where the evidence starts and ends in the recording, from the transcript's timings for
    # the lines the AI cited (an end is None on audits made before line citations).
    evidence_offset_sec: Mapped[float | None] = mapped_column(Float)
    evidence_end_sec: Mapped[float | None] = mapped_column(Float)
    # Whether the quote was found in the transcript (None: no quote, or nothing to check).
    quote_verified: Mapped[bool | None] = mapped_column(Boolean)
    reason: Mapped[str | None] = mapped_column(Text)  # the model's short justification
    # Tracked metrics only, and only when the outcome is NO: which of the metric's reasons
    # applied ("Other" when none fitted). This is the column insights group by.
    reason_category: Mapped[str | None] = mapped_column(String(120))
    # The AI could not reach a confident outcome after weighing everything (the evidence is
    # genuinely ambiguous): the outcome stands, but a person should confirm it.
    needs_review: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    review_reason: Mapped[str | None] = mapped_column(Text)

    audit: Mapped[CallAudit] = relationship(back_populates="items")


class AiUsage(Base):
    """One billed AI request: a Gemini request or a transcription, with its cost.

    Written when the job step that made the request ends (see app.costs.usage). Costs are
    computed when the request ran, with the unit prices stored alongside, so later price
    changes never rewrite history. Kept when a call or process is deleted (the money was
    spent), with the link set to NULL.
    """

    __tablename__ = "ai_usage"
    __table_args__ = (Index("ix_ai_usage_created_at", "created_at"),)

    id: Mapped[uuid.UUID] = _pk()
    portfolio_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("portfolios.id", ondelete="SET NULL"), index=True
    )
    call_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("calls.id", ondelete="SET NULL"), index=True
    )
    provider: Mapped[str] = mapped_column(String(20), nullable=False)  # gemini | assemblyai
    # quick_audit | merged | checklist | feedback | ideal | ask_ai | kb_check | transcription
    step: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    thinking_level: Mapped[str | None] = mapped_column(String(16))
    backend: Mapped[str | None] = mapped_column(String(16))  # developer | vertex
    input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cached_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    thinking_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    audio_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    audio_seconds: Mapped[float | None] = mapped_column(Float)
    cost_usd: Mapped[Any] = mapped_column(Numeric(14, 6), nullable=False, default=0)
    # What the cached part of the input would have cost at the full input price, minus what
    # it did cost.
    saved_usd: Mapped[Any] = mapped_column(Numeric(14, 6), nullable=False, default=0)
    prices: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = _created_at()


class AppSetting(Base):
    """An organisation-wide setting an admin changes in the app: a key and a JSON value.

    ``ai_provider``: ``{"backend": "developer" | "vertex", "location": "global" | "us"}``, the
    Gemini service the AI requests go to (see app.judge.provider).
    """

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String(255))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


__all__ = [
    "Base",
    "JobState",
    "CLAIMABLE_STATES",
    "User",
    "Role",
    "Portfolio",
    "PortfolioMember",
    "OrgMember",
    "Agent",
    "Document",
    "Checklist",
    "ChecklistItem",
    "RubricVersion",
    "Call",
    "Job",
    "Report",
    "ReportItem",
    "Objection",
    "Verification",
    "RouterOverride",
    "DailyUsage",
    "AuditLog",
    "AgentPrompt",
    "ReportTemplate",
    "OutputSchema",
    "Scorecard",
    "ScorecardItem",
    "CallAudit",
    "CallAuditItem",
    "AiUsage",
    "AppSetting",
]
