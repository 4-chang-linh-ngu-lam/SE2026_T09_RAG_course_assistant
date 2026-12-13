"""Persist shortages_json on quiz_jobs for incomplete blueprint generation."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004_ai_quiz_shortages"
down_revision = "0003_ai_worker_recovery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "quiz_jobs",
        sa.Column(
            "shortages_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        schema="ai",
    )


def downgrade() -> None:
    op.drop_column("quiz_jobs", "shortages_json", schema="ai")
