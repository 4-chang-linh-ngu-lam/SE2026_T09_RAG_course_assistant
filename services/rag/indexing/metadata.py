"""PostgreSQL metadata for immutable indexing runs and retrieval generations."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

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
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from sqlalchemy.types import DateTime, Uuid

from ..contracts.indexing import IndexingKey

GENERATION_STATUSES = ("BUILDING", "ACTIVE", "RETIRED")
INDEXING_STATUSES = ("RUNNING", "VERIFIED", "FAILED")


def _json(value: dict) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    )


def _uuid(value: uuid.UUID | str) -> uuid.UUID:
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))


def _hash(value: str) -> str:
    if not isinstance(value, str) or len(value) != 64:
        raise ValueError("SHA-256 hex digest required")
    try:
        bytes.fromhex(value)
    except ValueError as error:
        raise ValueError("SHA-256 hex digest required") from error
    return value.lower()


class Base(DeclarativeBase):
    pass


class RetrievalGeneration(Base):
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
            postgresql_where="status = 'ACTIVE'",
        ),
        {"schema": "rag_data"},
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="BUILDING")
    configuration: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class DocumentIndexingRun(Base):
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
        CheckConstraint(
            "canonical_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_indexing_canonical_sha256",
        ),
        CheckConstraint(
            "indexing_identity_hash ~ '^[0-9a-f]{64}$'",
            name="ck_indexing_identity_sha256",
        ),
        {"schema": "rag_data"},
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    generation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("rag_data.retrieval_generations.id", ondelete="RESTRICT"),
        nullable=False,
    )
    document_version_id: Mapped[str] = mapped_column(String(128), nullable=False)
    canonical_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    indexing_identity: Mapped[dict] = mapped_column(JSONB, nullable=False)
    indexing_identity_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="RUNNING")
    attempt_token: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    worker_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    artifact_manifest_key: Mapped[str | None] = mapped_column(
        String(1024), nullable=True
    )
    artifact_manifest_sha256: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


def _row(value) -> dict:
    return {
        column.name: getattr(value, column.name) for column in value.__table__.columns
    }


class IndexingMetadataError(RuntimeError):
    pass


class IndexingAttemptConflict(IndexingMetadataError):
    pass


class IndexingFencingError(IndexingMetadataError):
    pass


class PostgresIndexingRepository:
    def __init__(self, engine):
        self.engine = engine

    def create_generation(self, name: str, configuration: dict) -> dict:
        if not isinstance(name, str) or not name.strip() or len(name) > 128:
            raise ValueError("valid generation name required")
        if not isinstance(configuration, dict) or not configuration:
            raise ValueError("generation configuration required")
        _json(configuration)
        with Session(self.engine) as session, session.begin():
            generation = RetrievalGeneration(name=name, configuration=configuration)
            session.add(generation)
            session.flush()
            return _row(generation)

    def get_generation(self, generation_id: uuid.UUID | str) -> dict | None:
        with Session(self.engine) as session:
            value = session.get(RetrievalGeneration, _uuid(generation_id))
            return _row(value) if value else None

    def active_generation(self) -> dict | None:
        with Session(self.engine) as session:
            value = session.scalar(
                select(RetrievalGeneration).where(
                    RetrievalGeneration.status == "ACTIVE"
                )
            )
            return _row(value) if value else None

    def start_indexing(
        self,
        generation_id: uuid.UUID | str,
        key: IndexingKey,
        *,
        attempt_token: uuid.UUID | str,
        worker_id: str = "local",
        lease_seconds: int = 60,
    ) -> dict:
        generation_id = _uuid(generation_id)
        attempt_token = _uuid(attempt_token)
        if not worker_id or lease_seconds < 3:
            raise ValueError(
                "worker identity and a lease of at least three seconds required"
            )
        lease_expiry = datetime.now(UTC) + timedelta(seconds=lease_seconds)
        with Session(self.engine) as session, session.begin():
            generation = session.get(
                RetrievalGeneration, generation_id, with_for_update=True
            )
            if generation is None or generation.status == "RETIRED":
                raise IndexingMetadataError("generation is not accepting indexing runs")
            run = session.scalar(
                select(DocumentIndexingRun)
                .where(
                    DocumentIndexingRun.generation_id == generation_id,
                    DocumentIndexingRun.document_version_id == key.document_version_id,
                    DocumentIndexingRun.canonical_sha256 == key.canonical_sha256,
                    DocumentIndexingRun.indexing_identity_hash == key.identity_hash,
                )
                .with_for_update()
            )
            if run is not None and run.status == "VERIFIED":
                return {"run": _row(run), "claimed": False}
            if (
                run is not None
                and run.status == "RUNNING"
                and run.attempt_token != attempt_token
                and run.lease_expires_at is not None
                and run.lease_expires_at > datetime.now(UTC)
            ):
                raise IndexingAttemptConflict("another attempt owns this indexing run")
            if run is None:
                run = DocumentIndexingRun(
                    generation_id=generation_id,
                    document_version_id=key.document_version_id,
                    canonical_sha256=key.canonical_sha256,
                    indexing_identity=key.indexing_identity,
                    indexing_identity_hash=key.identity_hash,
                    attempt_token=attempt_token,
                    worker_id=worker_id,
                    heartbeat_at=func.now(),
                    lease_expires_at=lease_expiry,
                )
                session.add(run)
            else:
                run.status = "RUNNING"
                run.attempt_token = attempt_token
                run.worker_id = worker_id
                run.heartbeat_at = func.now()
                run.lease_expires_at = lease_expiry
                run.artifact_manifest_key = None
                run.artifact_manifest_sha256 = None
                run.error_code = None
                run.verified_at = None
                run.updated_at = func.now()
            session.flush()
            return {"run": _row(run), "claimed": True}

    def heartbeat_indexing(
        self,
        run_id: uuid.UUID | str,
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
                update(DocumentIndexingRun)
                .where(
                    DocumentIndexingRun.id == _uuid(run_id),
                    DocumentIndexingRun.attempt_token == _uuid(attempt_token),
                    DocumentIndexingRun.worker_id == worker_id,
                    DocumentIndexingRun.status == "RUNNING",
                )
                .values(
                    heartbeat_at=func.now(),
                    lease_expires_at=expiry,
                    updated_at=func.now(),
                )
            )
            if result.rowcount != 1:
                raise IndexingFencingError("worker cannot renew this indexing lease")

    def requeue_expired_indexing(
        self, generation_id: uuid.UUID | str | None = None
    ) -> list[uuid.UUID]:
        with Session(self.engine) as session, session.begin():
            conditions = [
                DocumentIndexingRun.status == "RUNNING",
                DocumentIndexingRun.lease_expires_at < datetime.now(UTC),
            ]
            if generation_id is not None:
                conditions.append(
                    DocumentIndexingRun.generation_id == _uuid(generation_id)
                )
            runs = session.scalars(
                select(DocumentIndexingRun)
                .where(*conditions)
                .with_for_update(skip_locked=True)
            ).all()
            for run in runs:
                run.status = "FAILED"
                run.error_code = "LEASE_EXPIRED"
                run.lease_expires_at = None
                run.updated_at = func.now()
            session.flush()
            return [run.id for run in runs]

    def complete_indexing(
        self,
        run_id: uuid.UUID | str,
        attempt_token: uuid.UUID | str,
        *,
        artifact_manifest_key: str,
        artifact_manifest_sha256: str,
    ) -> dict:
        if not artifact_manifest_key:
            raise ValueError("artifact manifest key required")
        artifact_manifest_sha256 = _hash(artifact_manifest_sha256)
        with Session(self.engine) as session, session.begin():
            result = session.execute(
                update(DocumentIndexingRun)
                .where(
                    DocumentIndexingRun.id == _uuid(run_id),
                    DocumentIndexingRun.attempt_token == _uuid(attempt_token),
                    DocumentIndexingRun.status == "RUNNING",
                )
                .values(
                    status="VERIFIED",
                    artifact_manifest_key=artifact_manifest_key,
                    artifact_manifest_sha256=artifact_manifest_sha256,
                    error_code=None,
                    verified_at=func.now(),
                    updated_at=func.now(),
                )
                .returning(DocumentIndexingRun)
            )
            run = result.scalar_one_or_none()
            if run is None:
                raise IndexingFencingError(
                    "stale attempt cannot publish indexing metadata"
                )
            return _row(run)

    def fail_indexing(
        self,
        run_id: uuid.UUID | str,
        attempt_token: uuid.UUID | str,
        *,
        error_code: str,
    ) -> None:
        if not error_code or len(error_code) > 128:
            raise ValueError("bounded error code required")
        with Session(self.engine) as session, session.begin():
            result = session.execute(
                update(DocumentIndexingRun)
                .where(
                    DocumentIndexingRun.id == _uuid(run_id),
                    DocumentIndexingRun.attempt_token == _uuid(attempt_token),
                    DocumentIndexingRun.status == "RUNNING",
                )
                .values(status="FAILED", error_code=error_code, updated_at=func.now())
            )
            if result.rowcount != 1:
                raise IndexingFencingError(
                    "stale attempt cannot fail indexing metadata"
                )

    def get_run(self, run_id: uuid.UUID | str) -> dict | None:
        with Session(self.engine) as session:
            value = session.get(DocumentIndexingRun, _uuid(run_id))
            return _row(value) if value else None

    def artifact_references(self) -> list[dict]:
        with Session(self.engine) as session:
            return [
                _row(value)
                for value in session.scalars(
                    select(DocumentIndexingRun).where(
                        DocumentIndexingRun.artifact_manifest_key.is_not(None)
                    )
                ).all()
            ]

    def verified_run(
        self, generation_id: uuid.UUID | str, key: IndexingKey
    ) -> dict | None:
        with Session(self.engine) as session:
            value = session.scalar(
                select(DocumentIndexingRun).where(
                    DocumentIndexingRun.generation_id == _uuid(generation_id),
                    DocumentIndexingRun.document_version_id == key.document_version_id,
                    DocumentIndexingRun.canonical_sha256 == key.canonical_sha256,
                    DocumentIndexingRun.indexing_identity_hash == key.identity_hash,
                    DocumentIndexingRun.status == "VERIFIED",
                )
            )
            return _row(value) if value else None

    def activate_generation(
        self,
        generation_id: uuid.UUID | str,
        expected_keys: list[IndexingKey],
        *,
        retire_generation_id: uuid.UUID | str | None = None,
    ) -> dict:
        if not expected_keys:
            raise ValueError("coverage gate requires expected indexing keys")
        expected = {
            (key.document_version_id, key.canonical_sha256, key.identity_hash)
            for key in expected_keys
        }
        if len(expected) != len(expected_keys):
            raise ValueError("duplicate expected indexing keys")
        generation_id = _uuid(generation_id)
        with Session(self.engine) as session, session.begin():
            generation = session.get(
                RetrievalGeneration, generation_id, with_for_update=True
            )
            if generation is None or generation.status == "ACTIVE":
                raise IndexingMetadataError(
                    "generation must be BUILDING or RETIRED before activation"
                )
            verified = session.scalars(
                select(DocumentIndexingRun).where(
                    DocumentIndexingRun.generation_id == generation_id,
                    DocumentIndexingRun.status == "VERIFIED",
                )
            ).all()
            actual = {
                (
                    run.document_version_id,
                    run.canonical_sha256,
                    run.indexing_identity_hash,
                )
                for run in verified
            }
            missing = expected - actual
            if missing:
                raise IndexingMetadataError(
                    f"generation coverage incomplete: {len(missing)} missing runs"
                )
            session.execute(
                update(RetrievalGeneration)
                .where(RetrievalGeneration.status == "ACTIVE")
                .values(status="RETIRED", updated_at=func.now())
            )
            if retire_generation_id is not None:
                source = session.get(
                    RetrievalGeneration,
                    _uuid(retire_generation_id),
                    with_for_update=True,
                )
                if (
                    source is None
                    or source.id == generation_id
                    or source.status not in {"ACTIVE", "BUILDING", "RETIRED"}
                ):
                    raise IndexingMetadataError("invalid source generation retirement")
                source.status = "RETIRED"
                source.updated_at = func.now()
            generation.status = "ACTIVE"
            generation.updated_at = func.now()
            session.flush()
            return _row(generation)

    def mark_deleted(self, document_version_ids: list[str]) -> int:
        if not document_version_ids:
            return 0
        with Session(self.engine) as session, session.begin():
            result = session.execute(
                update(DocumentIndexingRun)
                .where(
                    DocumentIndexingRun.document_version_id.in_(document_version_ids)
                )
                .values(status="DELETED", updated_at=func.now())
            )
            return result.rowcount

    def lineage_for_versions(self, document_version_ids: list[str]) -> list[dict]:
        if not document_version_ids:
            return []
        with Session(self.engine) as session:
            values = session.scalars(
                select(DocumentIndexingRun).where(
                    DocumentIndexingRun.document_version_id.in_(document_version_ids)
                )
            ).all()
            return [_row(value) for value in values]

    def restore_metadata(self, generations: list[dict], runs: list[dict]) -> None:
        with Session(self.engine) as session, session.begin():
            for generation in generations:
                if session.get(RetrievalGeneration, generation["id"]) is not None:
                    raise IndexingMetadataError(
                        "restore target generation already exists"
                    )
                session.add(RetrievalGeneration(**generation))
            for run in runs:
                if session.get(DocumentIndexingRun, run["id"]) is not None:
                    raise IndexingMetadataError(
                        "restore target indexing run already exists"
                    )
                session.add(DocumentIndexingRun(**run))

    def status_counts(self, generation_id: uuid.UUID | str) -> dict[str, int]:
        with Session(self.engine) as session:
            rows = session.execute(
                select(DocumentIndexingRun.status, func.count())
                .where(DocumentIndexingRun.generation_id == _uuid(generation_id))
                .group_by(DocumentIndexingRun.status)
            ).all()
            return {status: count for status, count in rows}
