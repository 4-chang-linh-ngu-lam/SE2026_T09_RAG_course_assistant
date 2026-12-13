"""Add Practice answer scoring/first-check analytics columns and QuestionItem model_answer."""

import sqlalchemy as sa
from alembic import op

revision = "0006_practice_model_answer"
down_revision = "0005_exam_export_jobs"
branch_labels = None
depends_on = None

SCHEMA = "learning"


def upgrade() -> None:
    op.add_column(
        "question_items",
        sa.Column("model_answer", sa.Text(), nullable=False, server_default=""),
        schema=SCHEMA,
    )
    op.add_column(
        "practice_answers",
        sa.Column("score", sa.Numeric(8, 2), nullable=True),
        schema=SCHEMA,
    )
    op.add_column(
        "practice_answers",
        sa.Column("max_score", sa.Numeric(8, 2), nullable=True),
        schema=SCHEMA,
    )
    op.add_column(
        "practice_answers",
        sa.Column("check_count", sa.Integer(), nullable=False, server_default="0"),
        schema=SCHEMA,
    )
    op.add_column(
        "practice_answers",
        sa.Column("first_check_correct", sa.Boolean(), nullable=True),
        schema=SCHEMA,
    )
    op.add_column(
        "practice_answers",
        sa.Column("first_check_score", sa.Numeric(8, 2), nullable=True),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("practice_answers", "first_check_score", schema=SCHEMA)
    op.drop_column("practice_answers", "first_check_correct", schema=SCHEMA)
    op.drop_column("practice_answers", "check_count", schema=SCHEMA)
    op.drop_column("practice_answers", "max_score", schema=SCHEMA)
    op.drop_column("practice_answers", "score", schema=SCHEMA)
    op.drop_column("question_items", "model_answer", schema=SCHEMA)
