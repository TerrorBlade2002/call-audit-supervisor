"""AI cost tracking (ai_usage) and the QA audit's needs-human-review flags

* ``ai_usage`` — one row per billed AI request (Gemini request or transcription) with its
  token counts, cost and cache saving. Links to the call and process are SET NULL on delete.
* ``call_audit_items.needs_review`` / ``review_reason`` and ``call_audits.needs_review`` —
  the AI's flag that an item's evidence was genuinely ambiguous and a person should confirm it.

Additive only: a worker on the previous release keeps running while this is applied.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-20
"""

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS ai_usage (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            portfolio_id UUID REFERENCES portfolios(id) ON DELETE SET NULL,
            call_id UUID REFERENCES calls(id) ON DELETE SET NULL,
            provider VARCHAR(20) NOT NULL,
            step VARCHAR(32) NOT NULL,
            model VARCHAR(64) NOT NULL,
            thinking_level VARCHAR(16),
            backend VARCHAR(16),
            input_tokens INTEGER NOT NULL DEFAULT 0,
            cached_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            thinking_tokens INTEGER NOT NULL DEFAULT 0,
            audio_tokens INTEGER NOT NULL DEFAULT 0,
            audio_seconds DOUBLE PRECISION,
            cost_usd NUMERIC(14, 6) NOT NULL DEFAULT 0,
            saved_usd NUMERIC(14, 6) NOT NULL DEFAULT 0,
            prices JSONB,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_ai_usage_portfolio_id ON ai_usage (portfolio_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_ai_usage_call_id ON ai_usage (call_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_ai_usage_created_at ON ai_usage (created_at)")
    op.execute(
        "ALTER TABLE call_audit_items ADD COLUMN IF NOT EXISTS needs_review BOOLEAN "
        "NOT NULL DEFAULT false"
    )
    op.execute("ALTER TABLE call_audit_items ADD COLUMN IF NOT EXISTS review_reason TEXT")
    op.execute(
        "ALTER TABLE call_audits ADD COLUMN IF NOT EXISTS needs_review BOOLEAN "
        "NOT NULL DEFAULT false"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE call_audits DROP COLUMN IF EXISTS needs_review")
    op.execute("ALTER TABLE call_audit_items DROP COLUMN IF EXISTS review_reason")
    op.execute("ALTER TABLE call_audit_items DROP COLUMN IF EXISTS needs_review")
    op.execute("DROP TABLE IF EXISTS ai_usage")
