from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.common.db import Base, CreatedAt, UpdatedAt, UUIDPrimaryKey


class IndexStatus(StrEnum):
    READY = "READY"
    FAILED = "FAILED"


class GenerationStatus(StrEnum):
    BUILDING = "BUILDING"
    ACTIVE = "ACTIVE"
    RETIRED = "RETIRED"


class IndexingRunStatus(StrEnum):
    RUNNING = "RUNNING"
    VERIFIED = "VERIFIED"
    FAILED = "FAILED"
    DELETED = "DELETED"


class RetrievalGeneration(Base, UUIDPrimaryKey, CreatedAt, UpdatedAt):
    __tablename__ = "retrieval_generations"
    __table_args__ = (
        CheckConstraint(
            "status IN ('BUILDING', 'ACTIVE', 'RETIRED')",
            name="ck_retrieval_generation_status",
        ),
        Index(
            "uq_one_active_retrieval_generation",
            "status",
            unique=True,
            postgresql_where=text("status = 'ACTIVE'"),
        ),
    )

    name: Mapped[str] = mapped_column(String(128), unique=True)
    status: Mapped[str] = mapped_column(String(16), default=GenerationStatus.BUILDING.value)
    configuration: Mapped[dict] = mapped_column(JSONB)


class DocumentIndexingRun(Base, UUIDPrimaryKey, CreatedAt, UpdatedAt):
    __tablename__ = "document_indexing_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('RUNNING', 'VERIFIED', 'FAILED', 'DELETED')",
            name="ck_document_indexing_run_status",
        ),
        UniqueConstraint(
            "generation_id",
            "document_version_id",
            "canonical_sha256",
            "indexing_identity_hash",
            name="uq_document_indexing_identity",
        ),
        Index("idx_indexing_run_generation_status", "generation_id", "status"),
        Index("idx_indexing_run_lease_expiry", "status", "lease_expires_at"),
        Index("idx_indexing_run_version_status", "document_version_id", "status"),
        CheckConstraint(
            "canonical_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_indexing_canonical_sha256",
        ),
        CheckConstraint(
            "indexing_identity_hash ~ '^[0-9a-f]{64}$'",
            name="ck_indexing_identity_sha256",
        ),
    )

    generation_id: Mapped[UUID] = mapped_column(
        ForeignKey("ai.retrieval_generations.id", ondelete="RESTRICT")
    )
    document_version_id: Mapped[UUID]
    canonical_sha256: Mapped[str] = mapped_column(String(64))
    indexing_identity: Mapped[dict] = mapped_column(JSONB)
    indexing_identity_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default=IndexingRunStatus.RUNNING.value)
    attempt_token: Mapped[UUID | None]
    worker_id: Mapped[str | None] = mapped_column(String(128))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    artifact_prefix: Mapped[str | None] = mapped_column(Text)
    manifest_key: Mapped[str | None] = mapped_column(Text)
    manifest_sha256: Mapped[str | None] = mapped_column(String(64))
    qdrant_collection: Mapped[str | None] = mapped_column(String(128))
    error_code: Mapped[str | None] = mapped_column(String(64))


class IndexedDocumentVersion(Base, UpdatedAt):
    __tablename__ = "indexed_document_versions"
    __table_args__ = (
        Index("ix_indexed_document_rebuild", "status", "error_code", "retry_after"),
        Index("ix_indexed_document_build_requested", "build_requested_at"),
        CheckConstraint("source_sha256 ~ '^[0-9a-f]{64}$'", name="ck_indexed_document_source_hash"),
        CheckConstraint(
            "storage_backend IN ('local', 's3')",
            name="ck_indexed_document_storage_backend",
        ),
        CheckConstraint(
            "(status = 'READY' AND corpus_generation_id IS NOT NULL AND error_code IS NULL "
            "AND ((storage_backend = 'local' AND artifact_path IS NOT NULL) "
            "OR (storage_backend = 's3' AND artifact_manifest_key IS NOT NULL "
            "AND artifact_manifest_sha256 IS NOT NULL))) "
            "OR (status = 'FAILED' AND corpus_generation_id IS NULL AND artifact_path IS NULL "
            "AND artifact_manifest_key IS NULL AND artifact_manifest_sha256 IS NULL "
            "AND error_code IS NOT NULL)",
            name="ck_indexed_document_publication",
        ),
    )

    document_version_id: Mapped[UUID] = mapped_column(primary_key=True)
    document_id: Mapped[UUID | None]
    retry_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # A build was asked for (Document published or republished the version, or a grant
    # was met with no row) and ai-worker has not finished it yet.
    build_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[IndexStatus] = mapped_column(
        Enum(IndexStatus, native_enum=False, create_constraint=True, name="indexed_document_status")
    )
    corpus_generation_id: Mapped[UUID | None]
    indexing_run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("ai.document_indexing_runs.id", ondelete="SET NULL")
    )
    storage_backend: Mapped[str] = mapped_column(
        String(16), default="local", server_default=text("'local'")
    )
    source_sha256: Mapped[str] = mapped_column(String(64))
    artifact_path: Mapped[str | None] = mapped_column(Text)
    artifact_manifest_key: Mapped[str | None] = mapped_column(Text)
    artifact_manifest_sha256: Mapped[str | None] = mapped_column(String(64))
    error_code: Mapped[str | None] = mapped_column(String(64))
    build_attempts: Mapped[int] = mapped_column(default=0, server_default=text("0"))
