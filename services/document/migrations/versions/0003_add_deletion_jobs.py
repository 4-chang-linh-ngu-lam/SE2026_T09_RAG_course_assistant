"""Deletion tombstones, jobs and terminal version state.

Revision ID: data_0003
Revises: data_0002
"""

import sqlalchemy as sa
from alembic import op

revision = "data_0003"
down_revision = "data_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column(
            "deletion_mode", sa.String(16), nullable=False, server_default="NONE"
        ),
        schema="document_data",
    )
    op.add_column(
        "documents",
        sa.Column(
            "deletion_status", sa.String(16), nullable=False, server_default="ACTIVE"
        ),
        schema="document_data",
    )
    op.add_column(
        "documents",
        sa.Column("deletion_reason_code", sa.String(64), nullable=True),
        schema="document_data",
    )
    op.add_column(
        "documents",
        sa.Column("deletion_requested_by", sa.Uuid(), nullable=True),
        schema="document_data",
    )
    op.add_column(
        "documents",
        sa.Column("deletion_requested_at", sa.DateTime(timezone=True), nullable=True),
        schema="document_data",
    )
    op.drop_constraint(
        "ck_document_version_status", "document_versions", schema="document_data"
    )
    op.create_check_constraint(
        "ck_document_version_status",
        "document_versions",
        "status IN ('UPLOADED', 'PROCESSING', 'NEEDS_REVIEW', 'FAILED', 'CANONICAL_READY', 'INDEXING', 'INDEX_VERIFIED', 'DELETED')",
        schema="document_data",
    )
    op.create_table(
        "deletion_jobs",
        sa.Column("document_id", sa.Uuid(), primary_key=True),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("requested_by", sa.Uuid(), nullable=False),
        sa.Column("reason_code", sa.String(64), nullable=False),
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
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "mode IN ('SOFT_DELETE', 'HARD_DELETE')", name="ck_deletion_job_mode"
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'DONE', 'FAILED')",
            name="ck_deletion_job_status",
        ),
        sa.ForeignKeyConstraint(
            ["document_id"], ["document_data.documents.id"], ondelete="RESTRICT"
        ),
        schema="document_data",
    )
    op.create_index(
        "idx_deletion_job_status_lease",
        "deletion_jobs",
        ["status", "lease_expires_at"],
        schema="document_data",
    )


def downgrade() -> None:
    op.drop_index(
        "idx_deletion_job_status_lease", table_name="deletion_jobs", schema="document_data"
    )
    op.drop_table("deletion_jobs", schema="document_data")
    op.drop_constraint(
        "ck_document_version_status", "document_versions", schema="document_data"
    )
    op.create_check_constraint(
        "ck_document_version_status",
        "document_versions",
        "status IN ('UPLOADED', 'PROCESSING', 'NEEDS_REVIEW', 'FAILED', 'CANONICAL_READY', 'INDEXING', 'INDEX_VERIFIED')",
        schema="document_data",
    )
    op.drop_column("documents", "deletion_requested_at", schema="document_data")
    op.drop_column("documents", "deletion_requested_by", schema="document_data")
    op.drop_column("documents", "deletion_reason_code", schema="document_data")
    op.drop_column("documents", "deletion_status", schema="document_data")
    op.drop_column("documents", "deletion_mode", schema="document_data")
