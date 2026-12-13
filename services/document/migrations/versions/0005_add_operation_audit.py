"""Append-only operational audit without source content.

Revision ID: data_0005
Revises: data_0004
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "data_0005"
down_revision = "data_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "operation_audit",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("outcome", sa.String(24), nullable=False),
        sa.Column("actor_type", sa.String(32), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=True),
        sa.Column("document_id", sa.Uuid(), nullable=True),
        sa.Column("job_id", sa.Uuid(), nullable=True),
        sa.Column("reason_code", sa.String(64), nullable=True),
        sa.Column("details", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "outcome IN ('ACCEPTED', 'REQUESTED', 'SUCCEEDED', 'FAILED', "
            "'NEEDS_REVIEW', 'RETRY_SCHEDULED', 'REQUEUED')",
            name="ck_operation_audit_outcome",
        ),
        schema="document_data",
    )
    op.create_index(
        "idx_operation_audit_document",
        "operation_audit",
        ["document_id", "created_at"],
        schema="document_data",
    )
    op.create_index(
        "idx_operation_audit_tenant",
        "operation_audit",
        ["tenant_id", "created_at"],
        schema="document_data",
    )


def downgrade() -> None:
    op.drop_index(
        "idx_operation_audit_tenant", table_name="operation_audit", schema="document_data"
    )
    op.drop_index(
        "idx_operation_audit_document", table_name="operation_audit", schema="document_data"
    )
    op.drop_table("operation_audit", schema="document_data")
