"""QA scorecards, stored call audits, and media-only retention

Three things land together because they are one feature:

* ``scorecards`` / ``scorecard_items`` — the short, weighted, per-process QA scorecard a
  supervisor builds (separate from the detailed checklist on purpose).
* ``call_audits`` / ``call_audit_items`` — the stored result of scoring one call: unified
  score, HRD failures, executive summary, quick feedback, and per-item outcomes + evidence.
* Tracked metrics — ``scorecard_items.kind = 'METRIC'`` with its list of ``reasons``, and
  ``call_audit_items.reason_category``: outcomes recorded on every call but never scored.
* ``calls.media_purged_at`` — retention now deletes a call's recording and transcript but
  KEEPS the call row and every result attached to it. This column marks "media is gone".

Purely additive: no existing column or row is changed, so every existing report, checklist
and call is untouched.

Revision ID: 0016
Revises: 0015
Create Date: 2026-11-25
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def _uuid_pk() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        "id", postgresql.UUID(as_uuid=True), primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )


def upgrade() -> None:
    op.add_column("calls", sa.Column("media_purged_at", sa.DateTime(timezone=True)))

    op.create_table(
        "scorecards",
        _uuid_pk(),
        sa.Column(
            "portfolio_id", postgresql.UUID(as_uuid=True),
            sa.ForeignKey("portfolios.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("family_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("in_use", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("pass_threshold", sa.Integer(), nullable=False, server_default=sa.text("70")),
        sa.Column("process_brief", sa.Text()),
        sa.Column("call_types", postgresql.JSONB),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
    )
    op.create_index("ix_scorecards_portfolio_id", "scorecards", ["portfolio_id"])
    op.create_index("ix_scorecards_family_id", "scorecards", ["family_id"])
    op.create_index(
        "uq_scorecard_inuse", "scorecards", ["portfolio_id"], unique=True,
        postgresql_where=sa.text("in_use"),
    )

    op.create_table(
        "scorecard_items",
        _uuid_pk(),
        sa.Column(
            "scorecard_id", postgresql.UUID(as_uuid=True),
            sa.ForeignKey("scorecards.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("weight", sa.Float(), nullable=False, server_default=sa.text("5")),
        sa.Column("severity", sa.String(8), nullable=False, server_default="LRD"),
        sa.Column("scoring", sa.String(12), nullable=False, server_default="OBJECTIVE"),
        sa.Column("auditable", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("scored", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("guidance", sa.Text()),
        sa.Column("kind", sa.String(8), nullable=False, server_default="ITEM"),
        sa.Column("reasons", postgresql.JSONB),
    )
    op.create_index("ix_scorecard_items_scorecard_id", "scorecard_items", ["scorecard_id"])

    op.create_table(
        "call_audits",
        _uuid_pk(),
        sa.Column(
            "call_id", postgresql.UUID(as_uuid=True),
            sa.ForeignKey("calls.id", ondelete="CASCADE"), nullable=False, unique=True,
        ),
        sa.Column(
            # DEFERRED: deleting a portfolio removes its scorecards and (through its calls)
            # these rows in one statement; an immediate check would depend on the order
            # Postgres happens to run the cascades in. See the model for the full note.
            "scorecard_id", postgresql.UUID(as_uuid=True),
            sa.ForeignKey("scorecards.id", deferrable=True, initially="DEFERRED"),
            nullable=False,
        ),
        sa.Column("score_pct", sa.Float()),
        sa.Column("points_awarded", sa.Float(), nullable=False, server_default=sa.text("0")),
        sa.Column("points_possible", sa.Float(), nullable=False, server_default=sa.text("0")),
        sa.Column("hrd_total", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("hrd_failed", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("pass_threshold", sa.Integer(), nullable=False, server_default=sa.text("70")),
        sa.Column("executive_summary", sa.Text()),
        sa.Column("call_outcome", sa.String(160)),
        sa.Column("call_type", sa.String(80)),
        sa.Column("feedback", postgresql.JSONB),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
    )
    op.create_index("ix_call_audits_scorecard_id", "call_audits", ["scorecard_id"])
    op.create_index("ix_call_audits_created_at", "call_audits", ["created_at"])
    op.create_index("ix_call_audits_call_type", "call_audits", ["call_type"])

    op.create_table(
        "call_audit_items",
        _uuid_pk(),
        sa.Column(
            "audit_id", postgresql.UUID(as_uuid=True),
            sa.ForeignKey("call_audits.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column(
            "scorecard_item_id", postgresql.UUID(as_uuid=True),
            sa.ForeignKey("scorecard_items.id", deferrable=True, initially="DEFERRED"),
            nullable=False,
        ),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("awarded", sa.Float(), nullable=False, server_default=sa.text("0")),
        sa.Column("possible", sa.Float(), nullable=False, server_default=sa.text("0")),
        sa.Column("evidence_quote", sa.Text()),
        sa.Column("evidence_offset_sec", sa.Float()),
        sa.Column("reason", sa.Text()),
        sa.Column("reason_category", sa.String(120)),
    )
    op.create_index("ix_call_audit_items_audit_id", "call_audit_items", ["audit_id"])
    op.create_index(
        "ix_call_audit_items_scorecard_item_id", "call_audit_items", ["scorecard_item_id"]
    )


def downgrade() -> None:
    op.drop_table("call_audit_items")
    op.drop_table("call_audits")
    op.drop_table("scorecard_items")
    op.drop_table("scorecards")
    op.drop_column("calls", "media_purged_at")
