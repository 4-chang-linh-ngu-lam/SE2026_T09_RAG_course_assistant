"""Add durable, fenced AI index recovery requests."""

import sqlalchemy as sa
from alembic import op

revision = "0006_index_recovery_jobs"
down_revision = "0005_learning_ai_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    status = sa.Enum(
        "ACCEPTED",
        "PROCESSING",
        "WAITING_DOCUMENT",
        "SUCCEEDED",
        "FAILED",
        name="ai_index_recovery_status",
        native_enum=False,
        create_constraint=True,
        schema="ai",
    )
    op.create_table(
        "index_recovery_jobs",
        sa.Column("recovery_key", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("document_version_id", sa.Uuid(), nullable=False),
        sa.Column("expected_index_ref", sa.String(length=512), nullable=False),
        sa.Column("target_compatibility_id", sa.String(length=512), nullable=False),
        sa.Column("status", status, server_default="ACCEPTED", nullable=False),
        sa.Column("document_job_id", sa.Uuid(), nullable=True),
        sa.Column("result_index_ref", sa.String(length=512), nullable=True),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_action_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error_code", sa.String(length=80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.CheckConstraint("attempts >= 0", name="ck_ai_index_recovery_attempts"),
        sa.CheckConstraint(
            "(status = 'SUCCEEDED' AND result_index_ref IS NOT NULL AND error_code IS NULL) OR "
            "(status != 'SUCCEEDED' AND result_index_ref IS NULL)",
            name="ck_ai_index_recovery_result",
        ),
        sa.CheckConstraint(
            "(status = 'FAILED') = (error_code IS NOT NULL)",
            name="ck_ai_index_recovery_error",
        ),
        sa.CheckConstraint(
            "(lease_until IS NULL AND run_id IS NULL) OR "
            "(lease_until IS NOT NULL AND run_id IS NOT NULL)",
            name="ck_ai_index_recovery_lease",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ai_index_recovery_jobs"),
        sa.UniqueConstraint("recovery_key", name="uq_ai_index_recovery_key"),
        schema="ai",
    )
    op.create_index(
        "uq_ai_index_recovery_active_version",
        "index_recovery_jobs",
        ["document_version_id"],
        unique=True,
        schema="ai",
        postgresql_where=sa.text("status IN ('ACCEPTED','PROCESSING','WAITING_DOCUMENT')"),
    )
    op.create_index(
        "ix_ai_index_recovery_queue",
        "index_recovery_jobs",
        ["status", "next_action_at", "created_at"],
        schema="ai",
    )


def downgrade() -> None:
    op.drop_index("ix_ai_index_recovery_queue", table_name="index_recovery_jobs", schema="ai")
    op.drop_index(
        "uq_ai_index_recovery_active_version", table_name="index_recovery_jobs", schema="ai"
    )
    op.drop_table("index_recovery_jobs", schema="ai")
