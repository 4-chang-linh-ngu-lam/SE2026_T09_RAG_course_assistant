"""Add exam_export_jobs table for sandboxed LaTeX PDF export.

Revision ID: 0005_exam_export_jobs
Revises: 0004_grades_appeals_adjustments
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005_exam_export_jobs"
down_revision = "0004_grades_appeals_adjustments"
branch_labels = None
depends_on = None

SCHEMA = "learning"


def _jsonb():
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=None), "postgresql")


def upgrade() -> None:
    op.create_table(
        "exam_export_jobs",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("school_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("class_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            "activity_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey(f"{SCHEMA}.activities.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "activity_version_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey(f"{SCHEMA}.activity_versions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("requested_by", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="QUEUED"),
        sa.Column("config_json", _jsonb(), nullable=False),
        sa.Column("snapshot_json", _jsonb(), nullable=False),
        sa.Column("forms_manifest_json", _jsonb(), nullable=True),
        sa.Column("output_files_json", _jsonb(), nullable=False),
        sa.Column("compile_errors_json", _jsonb(), nullable=False),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        schema=SCHEMA,
    )
    op.create_index(
        "idx_exam_export_jobs_version",
        "exam_export_jobs",
        ["activity_version_id", "created_at"],
        schema=SCHEMA,
    )
    op.create_index(
        "idx_exam_export_jobs_queue",
        "exam_export_jobs",
        ["status", "created_at"],
        schema=SCHEMA,
    )
    op.create_index(
        "idx_exam_export_jobs_class",
        "exam_export_jobs",
        ["school_id", "class_id", "created_at"],
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_index("idx_exam_export_jobs_class", table_name="exam_export_jobs", schema=SCHEMA)
    op.drop_index("idx_exam_export_jobs_queue", table_name="exam_export_jobs", schema=SCHEMA)
    op.drop_index("idx_exam_export_jobs_version", table_name="exam_export_jobs", schema=SCHEMA)
    op.drop_table("exam_export_jobs", schema=SCHEMA)
