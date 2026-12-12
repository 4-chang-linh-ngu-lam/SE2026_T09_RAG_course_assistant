"""Persist the accepted AI generation difficulty with question versions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "0003_question_difficulty"
down_revision = "0002_attempt_submission_reason"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    if not inspector.has_table("question_versions", schema="learning"):
        raise RuntimeError("learning.question_versions must exist before difficulty migration")
    columns = {
        column["name"]: column
        for column in inspector.get_columns("question_versions", schema="learning")
    }
    difficulty = columns.get("difficulty")
    if difficulty is None:
        op.add_column(
            "question_versions",
            sa.Column("difficulty", sa.String(length=16), nullable=True),
            schema="learning",
        )
    elif difficulty["type"].length != 16 or not difficulty["nullable"]:
        raise RuntimeError("Existing question difficulty column does not match the accepted schema")

    constraints = {
        item["name"]: item
        for item in inspector.get_check_constraints("question_versions", schema="learning")
    }
    constraint = constraints.get("ck_question_versions_difficulty")
    if constraint is None:
        op.create_check_constraint(
            "ck_question_versions_difficulty",
            "question_versions",
            "difficulty IS NULL OR difficulty IN ('biet','hieu','van_dung')",
            schema="learning",
        )
    else:
        expression = str(constraint.get("sqltext", "")).lower()
        if not all(value in expression for value in ("difficulty", "biet", "hieu", "van_dung")):
            raise RuntimeError("Existing question difficulty constraint does not match the accepted enum")


def downgrade() -> None:
    op.drop_constraint(
        "ck_question_versions_difficulty", "question_versions", schema="learning"
    )
    op.drop_column("question_versions", "difficulty", schema="learning")
