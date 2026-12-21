"""App settings: organisation-wide settings an admin changes in the app

* ``app_settings`` — one row per setting (key, JSON value, who changed it and when). The first
  is ``ai_provider``: whether the AI requests go to the Gemini API or Vertex AI, and where.
  With no row, the environment (GEMINI_BACKEND) decides, as before.

Additive only: a worker on the previous release keeps running while this is applied.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-21
"""

from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS app_settings (
            key VARCHAR(64) PRIMARY KEY,
            value JSONB NOT NULL,
            updated_by VARCHAR(255),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS app_settings")
