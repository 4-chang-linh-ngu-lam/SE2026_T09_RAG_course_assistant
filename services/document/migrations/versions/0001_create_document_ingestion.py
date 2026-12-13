"""Document versions and active publication pointer.

Revision ID: data_0001
Revises:
"""

import sqlalchemy as sa
from alembic import op

revision = "data_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA IF NOT EXISTS document_data")
    op.create_table(
        "documents",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("active_version_id", sa.Uuid(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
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
        schema="document_data",
    )
    op.create_table(
        "document_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("original_filename", sa.String(256), nullable=False),
        sa.Column("media_type", sa.String(128), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("raw_object_key", sa.String(1024), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("processing_attempt_token", sa.Uuid(), nullable=True),
        sa.Column("canonical_manifest_key", sa.String(1024), nullable=True),
        sa.Column("canonical_manifest_sha256", sa.String(64), nullable=True),
        sa.Column("canonical_sha256", sa.String(64), nullable=True),
        sa.Column("idp_run_id", sa.String(128), nullable=True),
        sa.Column("indexing_run_id", sa.Uuid(), nullable=True),
        sa.Column("generation_id", sa.Uuid(), nullable=True),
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
        sa.CheckConstraint(
            "status IN ('UPLOADED', 'PROCESSING', 'NEEDS_REVIEW', 'FAILED', "
            "'CANONICAL_READY', 'INDEXING', 'INDEX_VERIFIED')",
            name="ck_document_version_status",
        ),
        sa.CheckConstraint(
            "source_sha256 ~ '^[0-9a-f]{64}$'", name="ck_document_source_sha256"
        ),
        sa.ForeignKeyConstraint(
            ["document_id"], ["document_data.documents.id"], ondelete="RESTRICT"
        ),
        sa.UniqueConstraint(
            "document_id", "sequence", name="uq_document_version_sequence"
        ),
        sa.UniqueConstraint(
            "document_id", "id", name="uq_document_version_document_id"
        ),
        schema="document_data",
    )
    op.create_index(
        "idx_document_version_document_status",
        "document_versions",
        ["document_id", "status"],
        schema="document_data",
    )


def downgrade() -> None:
    op.drop_index(
        "idx_document_version_document_status",
        table_name="document_versions",
        schema="document_data",
    )
    op.drop_table("document_versions", schema="document_data")
    op.drop_table("documents", schema="document_data")
