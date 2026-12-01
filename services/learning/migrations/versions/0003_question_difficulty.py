"""Persist the accepted AI generation difficulty with question versions."""

import sqlalchemy as sa
from alembic import op

revision = "0003_question_difficulty"
down_revision = "0002_attempt_submission_reason"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("question_versions", sa.Column("difficulty", sa.String(length=16)), schema="learning")
    op.create_check_constraint(
        "ck_question_versions_difficulty",
        "question_versions",
        "difficulty IS NULL OR difficulty IN ('biet','hieu','van_dung')",
        schema="learning",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_question_versions_difficulty", "question_versions", schema="learning"
    )
    op.drop_column("question_versions", "difficulty", schema="learning")
