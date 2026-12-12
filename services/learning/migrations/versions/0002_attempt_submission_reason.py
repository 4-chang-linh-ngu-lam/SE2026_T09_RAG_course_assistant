"""Persist attempt receipts, draft revisions, and assignment request identity.

Revision ID: 0002_attempt_submission_reason
Revises: 0001_learning_schema
"""

from alembic import op

revision = "0002_attempt_submission_reason"
down_revision = "0001_learning_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE learning.attempts "
        "ADD COLUMN IF NOT EXISTS submission_reason VARCHAR(16)"
    )
    op.execute(
        "ALTER TABLE learning.assessment_versions "
        "ADD COLUMN IF NOT EXISTS revision INTEGER NOT NULL DEFAULT 1"
    )
    op.execute(
        "ALTER TABLE learning.assignments "
        "ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR(160)"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_assignments_idempotency "
        "ON learning.assignments (idempotency_key)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE learning.attempts DROP COLUMN IF EXISTS submission_reason")
    op.execute("ALTER TABLE learning.assessment_versions DROP COLUMN IF EXISTS revision")
    op.execute("DROP INDEX IF EXISTS learning.uq_assignments_idempotency")
    op.execute("ALTER TABLE learning.assignments DROP COLUMN IF EXISTS idempotency_key")
