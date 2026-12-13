"""Document schema and conditional version-publication operations."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import ClassVar

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
    select,
    update,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from sqlalchemy.types import BigInteger, DateTime, Uuid

VERSION_STATUSES = (
    "UPLOADED",
    "PROCESSING",
    "NEEDS_REVIEW",
    "FAILED",
    "CANONICAL_READY",
    "INDEXING",
    "INDEX_VERIFIED",
)


def _uuid(value: uuid.UUID | str) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _row(value) -> dict:
    return {
        column.name: getattr(value, column.name) for column in value.__table__.columns
    }


class Base(DeclarativeBase):
    pass


class Document(Base):
    __tablename__ = "documents"
    __table_args__: ClassVar[dict] = {"schema": "document_data"}

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    active_version_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    deletion_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="NONE"
    )
    deletion_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="ACTIVE"
    )
    deletion_reason_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    deletion_requested_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    deletion_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class DeletionJob(Base):
    __tablename__ = "deletion_jobs"
    __table_args__ = (
        CheckConstraint(
            "mode IN ('SOFT_DELETE', 'HARD_DELETE')", name="ck_deletion_job_mode"
        ),
        CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'DONE', 'FAILED')",
            name="ck_deletion_job_status",
        ),
        Index("idx_deletion_job_status_lease", "status", "lease_expires_at"),
        {"schema": "document_data"},
    )

    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("document_data.documents.id", ondelete="RESTRICT"), primary_key=True
    )
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    requested_by: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    reason_code: Mapped[str] = mapped_column(String(64), nullable=False)
    attempt_token: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    worker_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class DocumentVersion(Base):
    __tablename__ = "document_versions"
    __table_args__ = (
        UniqueConstraint(
            "document_id", "sequence", name="uq_document_version_sequence"
        ),
        UniqueConstraint("document_id", "id", name="uq_document_version_document_id"),
        CheckConstraint(
            "status IN ('UPLOADED', 'PROCESSING', 'NEEDS_REVIEW', 'FAILED', "
            "'CANONICAL_READY', 'INDEXING', 'INDEX_VERIFIED', 'DELETED')",
            name="ck_document_version_status",
        ),
        CheckConstraint(
            "source_sha256 ~ '^[0-9a-f]{64}$'", name="ck_document_source_sha256"
        ),
        Index("idx_document_version_document_status", "document_id", "status"),
        Index("idx_document_version_lease_expiry", "status", "lease_expires_at"),
        {"schema": "document_data"},
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("document_data.documents.id", ondelete="RESTRICT"), nullable=False
    )
    sequence: Mapped[int] = mapped_column(nullable=False)
    original_filename: Mapped[str] = mapped_column(String(256), nullable=False)
    media_type: Mapped[str] = mapped_column(String(128), nullable=False)
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    source_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    raw_object_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    processing_attempt_token: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, nullable=True
    )
    worker_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    canonical_manifest_key: Mapped[str | None] = mapped_column(
        String(1024), nullable=True
    )
    canonical_manifest_sha256: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    canonical_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    idp_run_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    indexing_run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    generation_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class DocumentMetadataError(RuntimeError):
    pass


class DocumentAttemptConflict(DocumentMetadataError):
    pass


class DocumentPublicationError(DocumentMetadataError):
    pass


class PostgresDocumentRepository:
    def __init__(self, engine, *, allow_hard_delete: bool = False):
        self.engine = engine
        self.allow_hard_delete = allow_hard_delete

    def ensure_document(self, document_id: uuid.UUID | str) -> dict:
        document_id = _uuid(document_id)
        with Session(self.engine) as session, session.begin():
            value = session.get(Document, document_id)
            if value is None:
                value = Document(id=document_id)
                session.add(value)
                session.flush()
            return _row(value)

    def get_document(self, document_id: uuid.UUID | str) -> dict | None:
        with Session(self.engine) as session:
            value = session.get(Document, _uuid(document_id))
            return _row(value) if value else None

    def get_version(self, version_id: uuid.UUID | str) -> dict | None:
        with Session(self.engine) as session:
            value = session.get(DocumentVersion, _uuid(version_id))
            return _row(value) if value else None

    def artifact_references(self) -> list[dict]:
        with Session(self.engine) as session:
            return [
                _row(value) for value in session.scalars(select(DocumentVersion)).all()
            ]

    def list_published_versions(self) -> list[dict]:
        """Return active, non-deleted published document versions."""
        with Session(self.engine) as session:
            rows = session.scalars(
                select(DocumentVersion)
                .join(Document, Document.active_version_id == DocumentVersion.id)
                .where(
                    Document.deleted_at.is_(None),
                    Document.deletion_status == "ACTIVE",
                )
                .order_by(DocumentVersion.created_at, DocumentVersion.id)
            ).all()
            return [_row(value) for value in rows]

    def lineage_for_document(self, document_id: uuid.UUID | str) -> list[dict]:
        with Session(self.engine) as session:
            values = session.scalars(
                select(DocumentVersion)
                .where(DocumentVersion.document_id == _uuid(document_id))
                .order_by(DocumentVersion.sequence)
            ).all()
            return [_row(value) for value in values]

    def create_version(
        self,
        document_id: uuid.UUID | str,
        version_id: uuid.UUID | str,
        *,
        original_filename: str,
        media_type: str,
        byte_size: int,
        source_sha256: str,
        raw_object_key: str,
    ) -> dict:
        if not original_filename or len(original_filename) > 256:
            raise ValueError("valid original filename required")
        if not media_type or byte_size < 1 or not raw_object_key:
            raise ValueError("invalid uploaded version metadata")
        document_id = _uuid(document_id)
        with Session(self.engine) as session, session.begin():
            document = session.get(Document, document_id, with_for_update=True)
            if document is None or document.deleted_at is not None:
                raise DocumentMetadataError("document is not accepting versions")
            sequence = session.scalar(
                select(func.coalesce(func.max(DocumentVersion.sequence), 0) + 1).where(
                    DocumentVersion.document_id == document_id
                )
            )
            version = DocumentVersion(
                id=_uuid(version_id),
                document_id=document_id,
                sequence=sequence,
                original_filename=original_filename,
                media_type=media_type,
                byte_size=byte_size,
                source_sha256=source_sha256,
                raw_object_key=raw_object_key,
                status="UPLOADED",
            )
            session.add(version)
            session.flush()
            return _row(version)

    def begin_idp(
        self,
        version_id: uuid.UUID | str,
        attempt_token: uuid.UUID | str,
        *,
        worker_id: str = "local",
        lease_seconds: int = 60,
    ) -> dict:
        if not worker_id or lease_seconds < 3:
            raise ValueError(
                "worker identity and a lease of at least three seconds required"
            )
        lease_expiry = datetime.now(UTC) + timedelta(seconds=lease_seconds)
        with Session(self.engine) as session, session.begin():
            version = session.get(
                DocumentVersion, _uuid(version_id), with_for_update=True
            )
            if version is None:
                raise DocumentMetadataError("document version not found")
            if (
                version.status == "PROCESSING"
                and version.processing_attempt_token != _uuid(attempt_token)
                and version.lease_expires_at is not None
                and version.lease_expires_at > datetime.now(UTC)
            ):
                raise DocumentAttemptConflict("another IDP attempt owns this version")
            if version.status not in {
                "UPLOADED",
                "PROCESSING",
                "FAILED",
                "NEEDS_REVIEW",
            }:
                raise DocumentAttemptConflict(f"cannot start IDP from {version.status}")
            version.status = "PROCESSING"
            version.processing_attempt_token = _uuid(attempt_token)
            version.worker_id = worker_id
            version.heartbeat_at = func.now()
            version.lease_expires_at = lease_expiry
            version.error_code = None
            version.updated_at = func.now()
            session.flush()
            return _row(version)

    def heartbeat_idp(
        self,
        version_id: uuid.UUID | str,
        attempt_token: uuid.UUID | str,
        *,
        worker_id: str,
        lease_seconds: int,
    ) -> None:
        if lease_seconds < 3:
            raise ValueError("lease must be at least three seconds")
        expiry = datetime.now(UTC) + timedelta(seconds=lease_seconds)
        with Session(self.engine) as session, session.begin():
            result = session.execute(
                update(DocumentVersion)
                .where(
                    DocumentVersion.id == _uuid(version_id),
                    DocumentVersion.processing_attempt_token == _uuid(attempt_token),
                    DocumentVersion.worker_id == worker_id,
                    DocumentVersion.status == "PROCESSING",
                )
                .values(
                    heartbeat_at=func.now(),
                    lease_expires_at=expiry,
                    updated_at=func.now(),
                )
            )
            if result.rowcount != 1:
                raise DocumentAttemptConflict("worker cannot renew this IDP lease")

    def requeue_expired_idp(self) -> list[uuid.UUID]:
        with Session(self.engine) as session, session.begin():
            versions = session.scalars(
                select(DocumentVersion)
                .where(
                    DocumentVersion.status == "PROCESSING",
                    DocumentVersion.lease_expires_at < datetime.now(UTC),
                )
                .with_for_update(skip_locked=True)
            ).all()
            for version in versions:
                version.status = "FAILED"
                version.error_code = "LEASE_EXPIRED"
                version.lease_expires_at = None
                version.updated_at = func.now()
            session.flush()
            return [version.id for version in versions]

    def complete_idp(
        self,
        version_id: uuid.UUID | str,
        attempt_token: uuid.UUID | str,
        *,
        quality_passed: bool,
        canonical_manifest_key: str,
        canonical_manifest_sha256: str,
        canonical_sha256: str,
        idp_run_id: str,
    ) -> dict:
        with Session(self.engine) as session, session.begin():
            version = session.get(
                DocumentVersion, _uuid(version_id), with_for_update=True
            )
            if (
                version is None
                or version.status != "PROCESSING"
                or version.processing_attempt_token != _uuid(attempt_token)
            ):
                raise DocumentAttemptConflict(
                    "stale IDP attempt cannot update canonical metadata"
                )
            version.status = "CANONICAL_READY" if quality_passed else "NEEDS_REVIEW"
            version.canonical_manifest_key = canonical_manifest_key
            version.canonical_manifest_sha256 = canonical_manifest_sha256
            version.canonical_sha256 = canonical_sha256
            version.idp_run_id = idp_run_id
            version.updated_at = func.now()
            session.flush()
            return _row(version)

    def fail_idp(
        self,
        version_id: uuid.UUID | str,
        attempt_token: uuid.UUID | str,
        error_code: str,
    ) -> None:
        if not error_code or len(error_code) > 128:
            raise ValueError("bounded error code required")
        with Session(self.engine) as session, session.begin():
            version = session.get(
                DocumentVersion, _uuid(version_id), with_for_update=True
            )
            if (
                version is None
                or version.status != "PROCESSING"
                or version.processing_attempt_token != _uuid(attempt_token)
            ):
                raise DocumentAttemptConflict(
                    "stale IDP attempt cannot update failure metadata"
                )
            version.status = "FAILED"
            version.error_code = error_code
            version.updated_at = func.now()

    def mark_indexing(self, version_id: uuid.UUID | str) -> dict:
        with Session(self.engine) as session, session.begin():
            version = session.get(
                DocumentVersion, _uuid(version_id), with_for_update=True
            )
            if version is None or version.status not in {"CANONICAL_READY", "INDEXING"}:
                raise DocumentMetadataError("version is not ready for indexing")
            version.status = "INDEXING"
            version.updated_at = func.now()
            session.flush()
            return _row(version)

    def mark_index_verified(
        self,
        version_id: uuid.UUID | str,
        *,
        indexing_run_id: uuid.UUID | str,
        generation_id: uuid.UUID | str,
    ) -> dict:
        with Session(self.engine) as session, session.begin():
            version = session.get(
                DocumentVersion, _uuid(version_id), with_for_update=True
            )
            if version is None or version.status != "INDEXING":
                raise DocumentMetadataError(
                    "version is not awaiting indexing verification"
                )
            version.status = "INDEX_VERIFIED"
            version.indexing_run_id = _uuid(indexing_run_id)
            version.generation_id = _uuid(generation_id)
            version.updated_at = func.now()
            session.flush()
            return _row(version)

    def publish(self, version_id: uuid.UUID | str) -> dict:
        with Session(self.engine) as session, session.begin():
            candidate = session.get(
                DocumentVersion, _uuid(version_id), with_for_update=True
            )
            if candidate is None or candidate.status != "INDEX_VERIFIED":
                raise DocumentPublicationError(
                    "only an index-verified version can be published"
                )
            document = session.get(
                Document, candidate.document_id, with_for_update=True
            )
            if document is None or document.deleted_at is not None:
                raise DocumentPublicationError("deleted documents cannot be published")
            if document.active_version_id == candidate.id:
                return _row(candidate)
            if document.active_version_id is not None:
                current = session.get(DocumentVersion, document.active_version_id)
                if current is None or current.document_id != document.id:
                    raise DocumentPublicationError(
                        "current publication pointer is invalid"
                    )
                if candidate.sequence <= current.sequence:
                    raise DocumentPublicationError(
                        "publication cannot move to an older sequence"
                    )
            if not candidate.canonical_manifest_key or not candidate.canonical_sha256:
                raise DocumentPublicationError(
                    "canonical artifact reference is incomplete"
                )
            document.active_version_id = candidate.id
            document.updated_at = func.now()
            session.flush()
            return _row(candidate)

    def request_delete(
        self,
        document_id: uuid.UUID | str,
        *,
        requested_by: uuid.UUID | str,
        reason_code: str,
        mode: str = "SOFT_DELETE",
    ) -> dict:
        if mode not in {"SOFT_DELETE", "HARD_DELETE"}:
            raise ValueError("unsupported deletion mode")
        if mode == "HARD_DELETE" and not self.allow_hard_delete:
            raise DocumentPublicationError("hard delete must be explicitly enabled")
        if not reason_code or len(reason_code) > 64:
            raise ValueError("bounded deletion reason code required")
        document_id = _uuid(document_id)
        with Session(self.engine) as session, session.begin():
            document = session.get(Document, document_id, with_for_update=True)
            if document is None:
                raise DocumentMetadataError("document not found")
            existing = session.get(DeletionJob, document_id, with_for_update=True)
            if existing is not None and existing.mode != mode:
                raise DocumentPublicationError(
                    "deletion mode is already decided for this document"
                )
            if existing is None:
                existing = DeletionJob(
                    document_id=document_id,
                    mode=mode,
                    status="PENDING",
                    requested_by=_uuid(requested_by),
                    reason_code=reason_code,
                )
                session.add(existing)
            document.deleted_at = func.now()
            document.deletion_mode = mode
            document.deletion_status = "DELETING"
            document.deletion_reason_code = reason_code
            document.deletion_requested_by = _uuid(requested_by)
            document.deletion_requested_at = func.now()
            document.active_version_id = None
            document.updated_at = func.now()
            session.flush()
            return _row(existing)

    def get_deletion_job(self, document_id: uuid.UUID | str) -> dict | None:
        with Session(self.engine) as session:
            value = session.get(DeletionJob, _uuid(document_id))
            return _row(value) if value else None

    def claim_deletion(
        self,
        document_id: uuid.UUID | str,
        attempt_token: uuid.UUID | str,
        *,
        worker_id: str,
        lease_seconds: int = 60,
    ) -> dict:
        if lease_seconds < 3:
            raise ValueError("lease must be at least three seconds")
        expiry = datetime.now(UTC) + timedelta(seconds=lease_seconds)
        with Session(self.engine) as session, session.begin():
            job = session.get(DeletionJob, _uuid(document_id), with_for_update=True)
            if job is None:
                raise DocumentMetadataError("deletion job not found")
            if job.status == "DONE":
                return {"run": _row(job), "claimed": False}
            if (
                job.status == "RUNNING"
                and job.attempt_token != _uuid(attempt_token)
                and job.lease_expires_at is not None
                and job.lease_expires_at > datetime.now(UTC)
            ):
                raise DocumentAttemptConflict("another worker owns this deletion")
            job.status = "RUNNING"
            job.attempt_token = _uuid(attempt_token)
            job.worker_id = worker_id
            job.heartbeat_at = func.now()
            job.lease_expires_at = expiry
            job.error_code = None
            job.updated_at = func.now()
            session.flush()
            return {"run": _row(job), "claimed": True}

    def heartbeat_deletion(
        self,
        document_id: uuid.UUID | str,
        attempt_token: uuid.UUID | str,
        *,
        worker_id: str,
        lease_seconds: int,
    ) -> None:
        expiry = datetime.now(UTC) + timedelta(seconds=lease_seconds)
        with Session(self.engine) as session, session.begin():
            result = session.execute(
                update(DeletionJob)
                .where(
                    DeletionJob.document_id == _uuid(document_id),
                    DeletionJob.attempt_token == _uuid(attempt_token),
                    DeletionJob.worker_id == worker_id,
                    DeletionJob.status == "RUNNING",
                )
                .values(
                    heartbeat_at=func.now(),
                    lease_expires_at=expiry,
                    updated_at=func.now(),
                )
            )
            if result.rowcount != 1:
                raise DocumentAttemptConflict("worker cannot renew deletion lease")

    def complete_deletion(
        self, document_id: uuid.UUID | str, attempt_token: uuid.UUID | str
    ) -> dict:
        with Session(self.engine) as session, session.begin():
            job = session.get(DeletionJob, _uuid(document_id), with_for_update=True)
            document = session.get(Document, _uuid(document_id), with_for_update=True)
            if (
                job is None
                or document is None
                or job.attempt_token != _uuid(attempt_token)
            ):
                raise DocumentAttemptConflict("stale deletion cannot complete")
            if job.mode == "HARD_DELETE":
                for version in session.scalars(
                    select(DocumentVersion).where(
                        DocumentVersion.document_id == document.id
                    )
                ).all():
                    version.status = "DELETED"
                    version.updated_at = func.now()
            job.status = "DONE"
            job.completed_at = func.now()
            job.lease_expires_at = None
            job.updated_at = func.now()
            document.deletion_status = "DELETED"
            document.updated_at = func.now()
            session.flush()
            return _row(job)

    def fail_deletion(
        self,
        document_id: uuid.UUID | str,
        attempt_token: uuid.UUID | str,
        error_code: str,
    ) -> None:
        with Session(self.engine) as session, session.begin():
            job = session.get(DeletionJob, _uuid(document_id), with_for_update=True)
            if job is None or job.attempt_token != _uuid(attempt_token):
                raise DocumentAttemptConflict("stale deletion cannot fail")
            job.status = "FAILED"
            job.error_code = error_code[:128]
            job.lease_expires_at = None
            job.updated_at = func.now()

    def requeue_expired_deletions(self) -> list[uuid.UUID]:
        with Session(self.engine) as session, session.begin():
            jobs = session.scalars(
                select(DeletionJob)
                .where(
                    DeletionJob.status == "RUNNING",
                    DeletionJob.lease_expires_at < datetime.now(UTC),
                )
                .with_for_update(skip_locked=True)
            ).all()
            for job in jobs:
                job.status = "FAILED"
                job.error_code = "LEASE_EXPIRED"
                job.lease_expires_at = None
                job.updated_at = func.now()
            session.flush()
            return [job.document_id for job in jobs]

    def restore_document(
        self,
        document_id: uuid.UUID | str,
        *,
        version_id: uuid.UUID | str,
    ) -> dict:
        with Session(self.engine) as session, session.begin():
            document = session.get(Document, _uuid(document_id), with_for_update=True)
            if document is None or document.deletion_mode != "SOFT_DELETE":
                raise DocumentPublicationError(
                    "only a soft-deleted document can be restored"
                )
            document.deleted_at = None
            document.deletion_mode = "NONE"
            document.deletion_status = "ACTIVE"
            latest = session.get(DocumentVersion, _uuid(version_id))
            if (
                latest is None
                or latest.document_id != document.id
                or latest.status != "INDEX_VERIFIED"
            ):
                raise DocumentPublicationError(
                    "restore candidate is not an index-verified version of this document"
                )
            document.active_version_id = latest.id
            document.updated_at = func.now()
            session.flush()
            return _row(document)

    def restore_metadata(
        self, document: dict, versions: list[dict], deletion_job: dict | None
    ) -> None:
        if self.get_document(document["id"]) is not None:
            raise DocumentMetadataError("restore target document already exists")
        with Session(self.engine) as session, session.begin():
            session.add(Document(**document))
            for version in versions:
                session.add(DocumentVersion(**version))
            if deletion_job is not None:
                session.add(DeletionJob(**deletion_job))

    def delete_metadata(self, document_id: uuid.UUID | str) -> None:
        with Session(self.engine) as session, session.begin():
            session.execute(
                DeletionJob.__table__.delete().where(
                    DeletionJob.document_id == _uuid(document_id)
                )
            )
            session.execute(
                DocumentVersion.__table__.delete().where(
                    DocumentVersion.document_id == _uuid(document_id)
                )
            )
            session.execute(
                Document.__table__.delete().where(Document.id == _uuid(document_id))
            )

    def clear_active_version(self, document_id: uuid.UUID | str) -> None:
        with Session(self.engine) as session, session.begin():
            document = session.get(Document, _uuid(document_id), with_for_update=True)
            if document is not None:
                document.active_version_id = None
                document.updated_at = func.now()

    def active_version(self, document_id: uuid.UUID | str) -> dict | None:
        with Session(self.engine) as session:
            document = session.get(Document, _uuid(document_id))
            if document is None or document.active_version_id is None:
                return None
            version = session.get(DocumentVersion, document.active_version_id)
            if version is None or version.document_id != document.id:
                raise DocumentPublicationError(
                    "active version does not belong to document"
                )
            return _row(version)
