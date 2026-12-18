"""Per-portfolio transcription + AI model; drop objection embeddings and checklists.requires_kb

* ``portfolios.transcription_model`` — the speech-to-text model for a portfolio's calls:
  ``assemblyai-stt-3-7`` (default), ``universal-2``, or ``none`` (the AI audits straight from
  the recording, no transcript). ``portfolios.ai_model`` — the Gemini model for every AI step
  (``gemini-4-hydrogen`` default, or ``gemini-3.8-flash``). Both admin-set, read live.
* ``calls.transcription_model`` / ``calls.ai_model`` — what actually processed each call,
  recorded when it happened. NULL on calls processed before this migration.
* ``objections.embedding`` is dropped: the embeddings fed an objection-grouping view that no
  screen ever showed. The objections themselves (text, category, cleared) are kept.
* ``checklists.requires_kb`` is dropped: the checkbox was stored but never read by any step.

Existing portfolios move to the new defaults on deploy (STT-3.7 + gemini-4-hydrogen), which is
the product decision. Written with IF [NOT] EXISTS so a database built from the current models
(``alembic upgrade 0001 && alembic stamp head``) and an incrementally migrated one both work.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-12
"""

from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE portfolios ADD COLUMN IF NOT EXISTS transcription_model VARCHAR(32) "
        "NOT NULL DEFAULT 'assemblyai-stt-3-7'"
    )
    op.execute(
        "ALTER TABLE portfolios ADD COLUMN IF NOT EXISTS ai_model VARCHAR(64) "
        "NOT NULL DEFAULT 'gemini-4-hydrogen'"
    )
    op.execute("ALTER TABLE calls ADD COLUMN IF NOT EXISTS transcription_model VARCHAR(32)")
    op.execute("ALTER TABLE calls ADD COLUMN IF NOT EXISTS ai_model VARCHAR(64)")
    op.execute("DROP INDEX IF EXISTS ix_objections_embedding")
    op.execute("ALTER TABLE objections DROP COLUMN IF EXISTS embedding")
    op.execute("ALTER TABLE checklists DROP COLUMN IF EXISTS requires_kb")


def downgrade() -> None:
    # The embeddings themselves are not restored (they were never shown anywhere); the column
    # comes back empty so an older build can still start against this database.
    op.execute(
        "ALTER TABLE checklists ADD COLUMN IF NOT EXISTS requires_kb BOOLEAN NOT NULL "
        "DEFAULT true"
    )
    op.execute("ALTER TABLE objections ADD COLUMN IF NOT EXISTS embedding vector(768)")
    op.execute("ALTER TABLE calls DROP COLUMN IF EXISTS ai_model")
    op.execute("ALTER TABLE calls DROP COLUMN IF EXISTS transcription_model")
    op.execute("ALTER TABLE portfolios DROP COLUMN IF EXISTS ai_model")
    op.execute("ALTER TABLE portfolios DROP COLUMN IF EXISTS transcription_model")
