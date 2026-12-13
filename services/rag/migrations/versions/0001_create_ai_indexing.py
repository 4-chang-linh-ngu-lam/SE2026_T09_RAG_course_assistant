"""AI retrieval generations and document indexing runs.

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "retrieval_generations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(128), nullable=False, unique=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("configuration", postgresql.JSONB(), nullable=False),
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
            "status IN ('BUILDING', 'ACTIVE', 'RETIRED')",
            name="ck_retrieval_generation_status",
        ),
        schema="rag_data",
    )
    op.create_index(
        "uq_one_active_retrieval_generation",
        "retrieval_generations",
        ["status"],
        unique=True,
        schema="rag_data",
        postgresql_where=sa.text("status = 'ACTIVE'"),
    )
    op.create_table(
        "document_indexing_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("generation_id", sa.Uuid(), nullable=False),
        sa.Column("document_version_id", sa.String(128), nullable=False),
        sa.Column("canonical_sha256", sa.String(64), nullable=False),
        sa.Column("indexing_identity", postgresql.JSONB(), nullable=False),
        sa.Column("indexing_identity_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempt_token", sa.Uuid(), nullable=False),
        sa.Column("artifact_manifest_key", sa.String(1024), nullable=True),
        sa.Column("artifact_manifest_sha256", sa.String(64), nullable=True),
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
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('RUNNING', 'VERIFIED', 'FAILED')",
            name="ck_document_indexing_run_status",
        ),
        sa.CheckConstraint(
            "canonical_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_indexing_canonical_sha256",
        ),
        sa.CheckConstraint(
            "indexing_identity_hash ~ '^[0-9a-f]{64}$'",
            name="ck_indexing_identity_sha256",
        ),
        sa.ForeignKeyConstraint(
            ["generation_id"],
            ["rag_data.retrieval_generations.id"],
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "generation_id",
            "document_version_id",
            "canonical_sha256",
            "indexing_identity_hash",
            name="uq_document_indexing_identity",
        ),
        schema="rag_data",
    )
    op.create_index(
        "idx_indexing_run_generation_status",
        "document_indexing_runs",
        ["generation_id", "status"],
        schema="rag_data",
    )


def downgrade() -> None:
    op.drop_index(
        "idx_indexing_run_generation_status",
        table_name="document_indexing_runs",
        schema="rag_data",
    )
    op.drop_table("document_indexing_runs", schema="rag_data")
    op.drop_index(
        "uq_one_active_retrieval_generation",
        table_name="retrieval_generations",
        schema="rag_data",
    )
    op.drop_table("retrieval_generations", schema="rag_data")
