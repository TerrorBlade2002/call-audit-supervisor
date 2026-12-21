"""Evidence clips: where each piece of QA-audit evidence ends, and whether its quote is real

* ``call_audit_items.evidence_end_sec`` — with ``evidence_offset_sec`` (the start), the stretch
  of the recording the evidence is on, from the transcript's timings for the cited lines.
* ``call_audit_items.quote_verified`` — whether the quote was found in the transcript.

Both are nullable and stay empty on audits made before this. Additive only: a worker on the
previous release keeps running while this is applied.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-21
"""

from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE call_audit_items ADD COLUMN IF NOT EXISTS evidence_end_sec DOUBLE PRECISION"
    )
    op.execute("ALTER TABLE call_audit_items ADD COLUMN IF NOT EXISTS quote_verified BOOLEAN")


def downgrade() -> None:
    op.execute("ALTER TABLE call_audit_items DROP COLUMN IF EXISTS quote_verified")
    op.execute("ALTER TABLE call_audit_items DROP COLUMN IF EXISTS evidence_end_sec")
