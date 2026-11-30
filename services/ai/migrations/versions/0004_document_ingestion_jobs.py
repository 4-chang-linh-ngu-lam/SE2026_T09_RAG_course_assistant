"""Add durable Document-to-AI ingestion submissions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004_document_ingestion_jobs"
down_revision = "0003_ai_worker_recovery"
branch_labels = None
depends_on = None


def upgrade() -> None:
    status = sa.Enum(
        "ACCEPTED",
        "PROCESSING",
        "SUCCEEDED",
        "FAILED",
        name="ai_ingestion_job_status",
        native_enum=False,
        create_constraint=True,
        schema="ai",
    )
    op.create_table(
        "ingestion_jobs",
        sa.Column("local_job_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("file_url", sa.Text(), nullable=False),
        sa.Column("file_headers", postgresql.JSONB(), nullable=False),
        sa.Column("status", status, server_default="ACCEPTED", nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("next_action_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("index_ref", sa.String(length=512), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "(status = 'SUCCEEDED' AND index_ref IS NOT NULL AND error_code IS NULL) OR "
            "(status != 'SUCCEEDED' AND index_ref IS NULL)",
            name="ck_ai_ingestion_success_result",
        ),
        sa.CheckConstraint(
            "(status = 'FAILED') = (error_code IS NOT NULL)",
            name="ck_ai_ingestion_failure_code",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("local_job_id", name="uq_ai_ingestion_local_job"),
        sa.UniqueConstraint("idempotency_key", name="uq_ai_ingestion_idempotency"),
        schema="ai",
    )
    op.create_index(
        "ix_ai_ingestion_queue",
        "ingestion_jobs",
        ["status", "next_action_at", "created_at"],
        schema="ai",
    )


def downgrade() -> None:
    op.drop_index("ix_ai_ingestion_queue", table_name="ingestion_jobs", schema="ai")
    op.drop_table("ingestion_jobs", schema="ai")
