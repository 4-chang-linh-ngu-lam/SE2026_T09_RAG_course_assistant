"""Add ADR-002 Blue/Green retrieval generations, indexing runs, and S3 pointer columns."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0008_data_plane_generations_and_runs"
down_revision = "0007_ai_index_build_attempts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "retrieval_generations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="BUILDING"),
        sa.Column("configuration", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "status IN ('BUILDING', 'ACTIVE', 'RETIRED')",
            name="ck_retrieval_generation_status",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", name="uq_retrieval_generations_name"),
        schema="ai",
    )
    op.create_index(
        "uq_one_active_retrieval_generation",
        "retrieval_generations",
        ["status"],
        unique=True,
        schema="ai",
        postgresql_where=sa.text("status = 'ACTIVE'"),
    )

    op.create_table(
        "document_indexing_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("generation_id", sa.Uuid(), nullable=False),
        sa.Column("document_version_id", sa.Uuid(), nullable=False),
        sa.Column("canonical_sha256", sa.String(length=64), nullable=False),
        sa.Column("indexing_identity", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("indexing_identity_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="RUNNING"),
        sa.Column("attempt_token", sa.Uuid(), nullable=True),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("artifact_prefix", sa.Text(), nullable=True),
        sa.Column("manifest_key", sa.Text(), nullable=True),
        sa.Column("manifest_sha256", sa.String(length=64), nullable=True),
        sa.Column("qdrant_collection", sa.String(length=128), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "status IN ('RUNNING', 'VERIFIED', 'FAILED', 'DELETED')",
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
            ["ai.retrieval_generations.id"],
            name="fk_document_indexing_runs_generation_id",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "generation_id",
            "document_version_id",
            "canonical_sha256",
            "indexing_identity_hash",
            name="uq_document_indexing_identity",
        ),
        schema="ai",
    )
    op.create_index(
        "idx_indexing_run_generation_status",
        "document_indexing_runs",
        ["generation_id", "status"],
        schema="ai",
    )
    op.create_index(
        "idx_indexing_run_lease_expiry",
        "document_indexing_runs",
        ["status", "lease_expires_at"],
        schema="ai",
    )
    op.create_index(
        "idx_indexing_run_version_status",
        "document_indexing_runs",
        ["document_version_id", "status"],
        schema="ai",
    )

    op.add_column(
        "indexed_document_versions",
        sa.Column("indexing_run_id", sa.Uuid(), nullable=True),
        schema="ai",
    )
    op.add_column(
        "indexed_document_versions",
        sa.Column("storage_backend", sa.String(length=16), nullable=False, server_default="local"),
        schema="ai",
    )
    op.add_column(
        "indexed_document_versions",
        sa.Column("artifact_manifest_key", sa.Text(), nullable=True),
        schema="ai",
    )
    op.add_column(
        "indexed_document_versions",
        sa.Column("artifact_manifest_sha256", sa.String(length=64), nullable=True),
        schema="ai",
    )
    op.create_foreign_key(
        "fk_indexed_document_versions_run_id",
        "indexed_document_versions",
        "document_indexing_runs",
        ["indexing_run_id"],
        ["id"],
        source_schema="ai",
        referent_schema="ai",
        ondelete="SET NULL",
    )
    op.drop_constraint(
        "ck_indexed_document_publication",
        "indexed_document_versions",
        schema="ai",
        type_="check",
    )
    op.create_check_constraint(
        "ck_indexed_document_publication",
        "indexed_document_versions",
        "(status = 'READY' AND corpus_generation_id IS NOT NULL AND error_code IS NULL "
        "AND ((storage_backend = 'local' AND artifact_path IS NOT NULL) "
        "OR (storage_backend = 's3' AND artifact_manifest_key IS NOT NULL "
        "AND artifact_manifest_sha256 IS NOT NULL))) "
        "OR (status = 'FAILED' AND corpus_generation_id IS NULL AND artifact_path IS NULL "
        "AND artifact_manifest_key IS NULL AND artifact_manifest_sha256 IS NULL "
        "AND error_code IS NOT NULL)",
        schema="ai",
    )
    op.create_check_constraint(
        "ck_indexed_document_storage_backend",
        "indexed_document_versions",
        "storage_backend IN ('local', 's3')",
        schema="ai",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_indexed_document_storage_backend",
        "indexed_document_versions",
        schema="ai",
        type_="check",
    )
    op.drop_constraint(
        "ck_indexed_document_publication",
        "indexed_document_versions",
        schema="ai",
        type_="check",
    )
    op.create_check_constraint(
        "ck_indexed_document_publication",
        "indexed_document_versions",
        "(status = 'READY' AND corpus_generation_id IS NOT NULL AND artifact_path IS NOT NULL "
        "AND error_code IS NULL) OR (status = 'FAILED' AND corpus_generation_id IS NULL "
        "AND artifact_path IS NULL AND error_code IS NOT NULL)",
        schema="ai",
    )
    op.drop_constraint(
        "fk_indexed_document_versions_run_id",
        "indexed_document_versions",
        schema="ai",
        type_="foreignkey",
    )
    op.drop_column("indexed_document_versions", "artifact_manifest_sha256", schema="ai")
    op.drop_column("indexed_document_versions", "artifact_manifest_key", schema="ai")
    op.drop_column("indexed_document_versions", "storage_backend", schema="ai")
    op.drop_column("indexed_document_versions", "indexing_run_id", schema="ai")

    op.drop_index("idx_indexing_run_version_status", table_name="document_indexing_runs", schema="ai")
    op.drop_index("idx_indexing_run_lease_expiry", table_name="document_indexing_runs", schema="ai")
    op.drop_index("idx_indexing_run_generation_status", table_name="document_indexing_runs", schema="ai")
    op.drop_table("document_indexing_runs", schema="ai")

    op.drop_index(
        "uq_one_active_retrieval_generation",
        table_name="retrieval_generations",
        schema="ai",
    )
    op.drop_table("retrieval_generations", schema="ai")
