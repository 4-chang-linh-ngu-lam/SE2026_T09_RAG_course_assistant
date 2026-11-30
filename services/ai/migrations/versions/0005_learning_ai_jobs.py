"""Add durable Learning-to-AI job acknowledgements and results."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005_learning_ai_jobs"
down_revision = "0004_document_ingestion_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    kind = sa.Enum(
        "QUESTION_GENERATION",
        "ESSAY_GRADING",
        name="ai_learning_job_type",
        native_enum=False,
        create_constraint=True,
        schema="ai",
    )
    status = sa.Enum(
        "ACCEPTED",
        "PROCESSING",
        "SUCCEEDED",
        "FAILED",
        name="ai_learning_job_status",
        native_enum=False,
        create_constraint=True,
        schema="ai",
    )
    op.create_table(
        "learning_ai_jobs",
        sa.Column("local_job_id", sa.Uuid(), nullable=False),
        sa.Column("kind", kind, nullable=False),
        sa.Column("status", status, server_default="ACCEPTED", nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("request_json", postgresql.JSONB(), nullable=False),
        sa.Column("result_json", postgresql.JSONB(), nullable=True),
        sa.Column("error_code", sa.String(length=80), nullable=True),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("next_action_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "(status = 'SUCCEEDED' AND result_json IS NOT NULL AND error_code IS NULL) OR "
            "(status != 'SUCCEEDED' AND result_json IS NULL)",
            name="ck_ai_learning_job_success_result",
        ),
        sa.CheckConstraint(
            "(status = 'FAILED') = (error_code IS NOT NULL)",
            name="ck_ai_learning_job_failure_code",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("local_job_id", name="uq_ai_learning_job_local_id"),
        sa.UniqueConstraint("idempotency_key", name="uq_ai_learning_job_idempotency"),
        schema="ai",
    )
    op.create_index(
        "ix_ai_learning_job_queue",
        "learning_ai_jobs",
        ["status", "next_action_at", "created_at"],
        schema="ai",
    )


def downgrade() -> None:
    op.drop_index("ix_ai_learning_job_queue", table_name="learning_ai_jobs", schema="ai")
    op.drop_table("learning_ai_jobs", schema="ai")
