"""Add AI runtime columns missing from the deployed legacy schema."""

from alembic import op

revision = "0009_ai_runtime_compatibility"
down_revision = "0008_ai_merge_budget_index"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE ai.indexed_document_versions "
        "ADD COLUMN IF NOT EXISTS build_requested_at TIMESTAMPTZ"
    )
    op.execute(
        "ALTER TABLE ai.indexed_document_versions "
        "ADD COLUMN IF NOT EXISTS build_attempts INTEGER NOT NULL DEFAULT 0"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_indexed_document_build_requested "
        "ON ai.indexed_document_versions (build_requested_at)"
    )
    op.execute(
        "ALTER TABLE ai.quiz_jobs "
        "ADD COLUMN IF NOT EXISTS shortages_json JSONB NOT NULL DEFAULT '[]'::jsonb"
    )
    op.execute(
        "ALTER TABLE ai.quiz_jobs "
        "ADD COLUMN IF NOT EXISTS job_mode VARCHAR(24) NOT NULL DEFAULT 'QUICK_QUIZ'"
    )
    op.execute("ALTER TABLE ai.quiz_jobs ADD COLUMN IF NOT EXISTS blueprint_json JSONB")
    op.execute("ALTER TABLE ai.quiz_jobs ADD COLUMN IF NOT EXISTS exam_critic_json JSONB")
    op.execute(
        "CREATE TABLE IF NOT EXISTS ai.quiz_unit_fact_cache ("
        "id UUID PRIMARY KEY DEFAULT gen_random_uuid(),"
        "cache_key VARCHAR(255) NOT NULL,"
        "document_version_id UUID NOT NULL,"
        "ku_id VARCHAR(128) NOT NULL,"
        "extractor_version VARCHAR(64) NOT NULL,"
        "is_exercise BOOLEAN NOT NULL DEFAULT FALSE,"
        "section_path_json JSONB NOT NULL DEFAULT '[]'::jsonb,"
        "facts_json JSONB NOT NULL DEFAULT '[]'::jsonb,"
        "level_counts_json JSONB NOT NULL DEFAULT '{}'::jsonb,"
        "created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
        "updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
        "CONSTRAINT uq_quiz_unit_fact_cache_key UNIQUE (cache_key)"
        ")"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_quiz_unit_fact_cache_doc_ver "
        "ON ai.quiz_unit_fact_cache (document_version_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ai.ix_quiz_unit_fact_cache_doc_ver")
    op.execute("DROP TABLE IF EXISTS ai.quiz_unit_fact_cache")
    op.execute("ALTER TABLE ai.quiz_jobs DROP COLUMN IF EXISTS exam_critic_json")
    op.execute("ALTER TABLE ai.quiz_jobs DROP COLUMN IF EXISTS blueprint_json")
    op.execute("ALTER TABLE ai.quiz_jobs DROP COLUMN IF EXISTS job_mode")
    op.execute("ALTER TABLE ai.quiz_jobs DROP COLUMN IF EXISTS shortages_json")
    op.execute("DROP INDEX IF EXISTS ai.ix_indexed_document_build_requested")
    op.execute("ALTER TABLE ai.indexed_document_versions DROP COLUMN IF EXISTS build_attempts")
    op.execute("ALTER TABLE ai.indexed_document_versions DROP COLUMN IF EXISTS build_requested_at")
