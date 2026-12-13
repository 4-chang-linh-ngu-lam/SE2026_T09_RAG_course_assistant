"""Persistent quiz fact cache and exam blueprint metadata on quiz_jobs."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005_ai_exam_blueprint_cache"
down_revision = "0004_ai_quiz_shortages"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "quiz_unit_fact_cache",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("cache_key", sa.String(length=255), nullable=False),
        sa.Column("document_version_id", sa.Uuid(), nullable=False),
        sa.Column("ku_id", sa.String(length=128), nullable=False),
        sa.Column("extractor_version", sa.String(length=64), nullable=False),
        sa.Column("is_exercise", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column(
            "section_path_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "facts_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "level_counts_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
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
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("cache_key", name="uq_quiz_unit_fact_cache_key"),
        schema="ai",
    )
    op.create_index(
        "ix_quiz_unit_fact_cache_doc_ver",
        "quiz_unit_fact_cache",
        ["document_version_id"],
        unique=False,
        schema="ai",
    )
    op.add_column(
        "quiz_jobs",
        sa.Column(
            "job_mode",
            sa.String(length=24),
            server_default="QUICK_QUIZ",
            nullable=False,
        ),
        schema="ai",
    )
    op.add_column(
        "quiz_jobs",
        sa.Column("blueprint_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        schema="ai",
    )
    op.add_column(
        "quiz_jobs",
        sa.Column("exam_critic_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        schema="ai",
    )


def downgrade() -> None:
    op.drop_column("quiz_jobs", "exam_critic_json", schema="ai")
    op.drop_column("quiz_jobs", "blueprint_json", schema="ai")
    op.drop_column("quiz_jobs", "job_mode", schema="ai")
    op.drop_index(
        "ix_quiz_unit_fact_cache_doc_ver", table_name="quiz_unit_fact_cache", schema="ai"
    )
    op.drop_table("quiz_unit_fact_cache", schema="ai")
