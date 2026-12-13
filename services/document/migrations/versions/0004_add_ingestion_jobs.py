"""Durable ingestion jobs with fairness and leases.

Revision ID: data_0004
Revises: data_0003
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "data_0004"
down_revision = "data_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ingestion_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=True),
        sa.Column("job_type", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=True),
        sa.Column("attempt_token", sa.Uuid(), nullable=True),
        sa.Column("worker_id", sa.String(256), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(128), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "job_type IN ('UPLOAD', 'RETRY_IDP', 'RETRY_INDEXING', 'DELETE')",
            name="ck_ingestion_job_type",
        ),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED', 'NEEDS_REVIEW', 'CANCELLED')",
            name="ck_ingestion_job_status",
        ),
        schema="document_data",
    )
    op.create_index(
        "idx_ingestion_job_claim",
        "ingestion_jobs",
        ["status", "priority", "available_at"],
        schema="document_data",
    )
    op.create_index(
        "idx_ingestion_job_tenant_status",
        "ingestion_jobs",
        ["tenant_id", "status"],
        schema="document_data",
    )
    op.create_index(
        "idx_ingestion_job_lease",
        "ingestion_jobs",
        ["status", "lease_expires_at"],
        schema="document_data",
    )
    op.create_index(
        "idx_ingestion_job_document",
        "ingestion_jobs",
        ["document_id", "version_id"],
        schema="document_data",
    )


def downgrade() -> None:
    op.drop_index(
        "idx_ingestion_job_document", table_name="ingestion_jobs", schema="document_data"
    )
    op.drop_index(
        "idx_ingestion_job_lease", table_name="ingestion_jobs", schema="document_data"
    )
    op.drop_index(
        "idx_ingestion_job_tenant_status",
        table_name="ingestion_jobs",
        schema="document_data",
    )
    op.drop_index(
        "idx_ingestion_job_claim", table_name="ingestion_jobs", schema="document_data"
    )
    op.drop_table("ingestion_jobs", schema="document_data")
