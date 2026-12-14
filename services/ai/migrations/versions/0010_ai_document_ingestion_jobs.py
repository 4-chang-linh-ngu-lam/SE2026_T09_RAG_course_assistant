"""Ensure durable Document-to-AI ingestion job storage exists."""

from alembic import op
from sqlalchemy import inspect

revision = "0010_ai_document_ingestion_jobs"
down_revision = "0009_ai_runtime_compatibility"
branch_labels = None
depends_on = None

_REQUIRED_COLUMNS = {
    "local_job_id",
    "document_id",
    "version_id",
    "idempotency_key",
    "file_url",
    "file_headers",
    "status",
    "run_id",
    "heartbeat_at",
    "attempts",
    "next_action_at",
    "index_ref",
    "error_code",
    "id",
    "created_at",
    "updated_at",
}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    if inspector.has_table("ingestion_jobs", schema="ai"):
        actual = {column["name"] for column in inspector.get_columns("ingestion_jobs", schema="ai")}
        if not _REQUIRED_COLUMNS <= actual:
            raise RuntimeError("Existing AI ingestion_jobs table is incompatible")
    else:
        op.execute(
            "CREATE TABLE ai.ingestion_jobs ("
            "local_job_id UUID NOT NULL,"
            "document_id UUID NOT NULL,"
            "version_id UUID NOT NULL,"
            "idempotency_key VARCHAR(200) NOT NULL,"
            "file_url TEXT NOT NULL,"
            "file_headers JSONB NOT NULL,"
            "status VARCHAR(16) NOT NULL DEFAULT 'ACCEPTED',"
            "run_id UUID,"
            "heartbeat_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
            "attempts INTEGER NOT NULL DEFAULT 0,"
            "next_action_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
            "index_ref VARCHAR(512),"
            "error_code VARCHAR(64),"
            "id UUID PRIMARY KEY DEFAULT gen_random_uuid(),"
            "created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
            "updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
            "CONSTRAINT uq_ai_ingestion_local_job UNIQUE (local_job_id),"
            "CONSTRAINT uq_ai_ingestion_idempotency UNIQUE (idempotency_key),"
            "CONSTRAINT ck_ai_ingestion_job_status CHECK "
            "(status IN ('ACCEPTED','PROCESSING','SUCCEEDED','FAILED')),"
            "CONSTRAINT ck_ai_ingestion_success_result CHECK "
            "((status = 'SUCCEEDED' AND index_ref IS NOT NULL AND error_code IS NULL) OR "
            "(status != 'SUCCEEDED' AND index_ref IS NULL)),"
            "CONSTRAINT ck_ai_ingestion_failure_code CHECK "
            "((status = 'FAILED') = (error_code IS NOT NULL))"
            ")"
        )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_ai_ingestion_queue "
        "ON ai.ingestion_jobs (status, next_action_at, created_at)"
    )


def downgrade() -> None:
    # Ingestion history is durable state; rollback must not erase accepted work.
    pass
