"""Gemini Helium as the default model; a per-process intelligence (thinking level)

* ``portfolios.thinking_level`` — how long the model thinks on the audit and report steps
  (MINIMAL / LOW / MEDIUM / HIGH / XHIGH), default MEDIUM. Admin-set, read live.
* ``calls.thinking_level`` — the level that actually processed each call. NULL on calls
  processed before this migration.
* ``portfolios.ai_model`` defaults to ``gemini-helium``, and every existing portfolio moves to
  Gemini Helium at MEDIUM on deploy: the product decision (2026-12-19).

Additive, so a worker still on the previous release keeps running while this is applied (it
does not know the new model and falls back to its own default until it is updated).

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-19
"""

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE portfolios ADD COLUMN IF NOT EXISTS thinking_level VARCHAR(16) "
        "NOT NULL DEFAULT 'MEDIUM'"
    )
    op.execute("ALTER TABLE calls ADD COLUMN IF NOT EXISTS thinking_level VARCHAR(16)")
    op.execute("ALTER TABLE portfolios ALTER COLUMN ai_model SET DEFAULT 'gemini-helium'")
    op.execute("UPDATE portfolios SET ai_model = 'gemini-helium', thinking_level = 'MEDIUM'")


def downgrade() -> None:
    op.execute("UPDATE portfolios SET ai_model = 'gemini-4-hydrogen'")
    op.execute("ALTER TABLE portfolios ALTER COLUMN ai_model SET DEFAULT 'gemini-4-hydrogen'")
    op.execute("ALTER TABLE calls DROP COLUMN IF EXISTS thinking_level")
    op.execute("ALTER TABLE portfolios DROP COLUMN IF EXISTS thinking_level")
