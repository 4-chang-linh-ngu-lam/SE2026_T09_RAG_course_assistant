"""Repository managing Blue/Green retrieval generations and leased indexing runs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from rag.contracts.indexing import IndexingKey
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError

from app.modules.indexing.models import (
    DocumentIndexingRun,
    GenerationStatus,
    IndexedDocumentVersion,
    IndexingRunStatus,
    IndexStatus,
    RetrievalGeneration,
)


class IndexingGenerationError(RuntimeError):
    """Domain error for invalid Blue/Green generation or run transitions."""


class IndexingAttemptConflict(IndexingGenerationError):
    """Raised when another worker currently owns an active indexing lease."""


class IndexingFencingError(IndexingGenerationError):
    """Raised when a stale attempt token tries to renew, complete, or fail a run."""


class IndexingCoverageError(IndexingGenerationError):
    """Raised when a generation lacks verified runs required by the activation gate."""


def _uuid(value: UUID | str) -> UUID:
    return value if isinstance(value, UUID) else UUID(str(value))


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _generation_row(generation: RetrievalGeneration) -> dict:
    return {
        "id": str(generation.id),
        "name": generation.name,
        "status": generation.status.value
        if isinstance(generation.status, GenerationStatus)
        else str(generation.status),
        "configuration": dict(generation.configuration or {}),
        "created_at": generation.created_at,
        "updated_at": generation.updated_at,
    }


def _run_row(run: DocumentIndexingRun) -> dict:
    return {
        "id": str(run.id),
        "generation_id": str(run.generation_id),
        "document_version_id": str(run.document_version_id),
        "canonical_sha256": run.canonical_sha256,
        "indexing_identity": dict(run.indexing_identity or {}),
        "indexing_identity_hash": run.indexing_identity_hash,
        "status": run.status.value
        if isinstance(run.status, IndexingRunStatus)
        else str(run.status),
        "attempt_token": str(run.attempt_token) if run.attempt_token else None,
        "worker_id": run.worker_id,
        "lease_expires_at": run.lease_expires_at,
        "artifact_prefix": run.artifact_prefix,
        "manifest_key": run.manifest_key,
        "artifact_manifest_key": run.manifest_key,
        "manifest_sha256": run.manifest_sha256,
        "artifact_manifest_sha256": run.manifest_sha256,
        "qdrant_collection": run.qdrant_collection,
        "error_code": run.error_code,
        "created_at": run.created_at,
        "updated_at": run.updated_at,
    }


def _served_runs(session) -> list[tuple[IndexedDocumentVersion, DocumentIndexingRun]]:
    """READY versions with the indexing run that currently serves them."""
    return list(
        session.execute(
            select(IndexedDocumentVersion, DocumentIndexingRun).join(
                DocumentIndexingRun,
                DocumentIndexingRun.id == IndexedDocumentVersion.indexing_run_id,
            ).where(IndexedDocumentVersion.status == IndexStatus.READY)
        ).all()
    )


def _repoint_served_versions(session, generation_id: UUID) -> int:
    """Point each served version at its VERIFIED run in ``generation_id``.

    Versions the generation has no matching run for (same canonical digest) keep
    their current run, so they keep reading the collection that holds them.
    A new corpus_generation_id drops retrievers cached with the old dense backend.
    """
    moved = 0
    for version, current in _served_runs(session):
        if current.generation_id == generation_id:
            continue
        target = session.scalar(
            select(DocumentIndexingRun)
            .where(
                DocumentIndexingRun.generation_id == generation_id,
                DocumentIndexingRun.document_version_id == version.document_version_id,
                DocumentIndexingRun.canonical_sha256 == current.canonical_sha256,
                DocumentIndexingRun.status == IndexingRunStatus.VERIFIED,
                DocumentIndexingRun.manifest_key.is_not(None),
            )
            .order_by(DocumentIndexingRun.updated_at.desc())
            .limit(1)
        )
        if target is None:
            continue
        version.indexing_run_id = target.id
        version.artifact_manifest_key = target.manifest_key
        version.artifact_manifest_sha256 = target.manifest_sha256
        version.corpus_generation_id = uuid4()
        moved += 1
    return moved


def _validate_sha256(value: str) -> str:
    if not isinstance(value, str) or len(value) != 64:
        raise ValueError("64-char SHA-256 hex digest required")
    bytes.fromhex(value)
    return value.lower()


class IndexingRunRepository:
    """Transactional Blue/Green generation and lease-fenced indexing run store."""

    def __init__(self, session_factory):
        self.session_factory = session_factory

    def create_generation(
        self,
        name: str,
        *,
        status: GenerationStatus | str = GenerationStatus.BUILDING,
        configuration: dict | None = None,
    ) -> dict:
        target_status = (
            status if isinstance(status, GenerationStatus) else GenerationStatus(status)
        )
        clean_name = name.strip()
        if not clean_name or len(clean_name) > 128:
            raise ValueError("generation name must be 1..128 characters")
        with self.session_factory.begin() as session:
            generation = RetrievalGeneration(
                name=clean_name,
                status=target_status,
                configuration=dict(configuration or {}),
            )
            session.add(generation)
            session.flush()
            return _generation_row(generation)

    def get_generation(self, generation_id: UUID | str) -> dict | None:
        with self.session_factory() as session:
            value = session.get(RetrievalGeneration, _uuid(generation_id))
            return _generation_row(value) if value is not None else None

    def active_generation(self) -> dict | None:
        with self.session_factory() as session:
            value = session.scalar(
                select(RetrievalGeneration).where(
                    RetrievalGeneration.status == GenerationStatus.ACTIVE
                )
            )
            return _generation_row(value) if value is not None else None

    def ensure_active_generation(
        self, name: str = "default", *, configuration: dict | None = None
    ) -> dict:
        existing = self.active_generation()
        if existing is not None:
            return existing
        try:
            return self.create_generation(
                name, status=GenerationStatus.ACTIVE, configuration=configuration
            )
        except IntegrityError:
            winner = self.active_generation()
            if winner is not None:
                return winner
            raise

    def retire_generation(self, generation_id: UUID | str) -> dict:
        gid = _uuid(generation_id)
        with self.session_factory.begin() as session:
            generation = session.get(RetrievalGeneration, gid, with_for_update=True)
            if generation is None:
                raise IndexingGenerationError("generation not found")
            generation.status = GenerationStatus.RETIRED
            session.flush()
            return _generation_row(generation)

    def start_indexing(
        self,
        generation_id: UUID | str,
        key: IndexingKey,
        *,
        attempt_token: UUID | str,
        worker_id: str = "local",
        lease_seconds: int = 60,
    ) -> dict:
        gid = _uuid(generation_id)
        doc_version_id = _uuid(key.document_version_id)
        token = _uuid(attempt_token)
        if not worker_id or len(worker_id) > 128 or lease_seconds < 3:
            raise ValueError(
                "worker_id (<=128 chars) and lease_seconds >= 3 required"
            )
        now = datetime.now(UTC)
        lease_expiry = now + timedelta(seconds=lease_seconds)

        with self.session_factory.begin() as session:
            generation = session.get(RetrievalGeneration, gid, with_for_update=True)
            if generation is None or generation.status == GenerationStatus.RETIRED:
                raise IndexingGenerationError("generation is not accepting indexing runs")
            run = session.scalar(
                select(DocumentIndexingRun)
                .where(
                    DocumentIndexingRun.generation_id == gid,
                    DocumentIndexingRun.document_version_id == doc_version_id,
                    DocumentIndexingRun.canonical_sha256 == key.canonical_sha256,
                    DocumentIndexingRun.indexing_identity_hash == key.identity_hash,
                )
                .with_for_update()
            )
            if run is not None and run.status == IndexingRunStatus.VERIFIED:
                return {"run": _run_row(run), "claimed": False}
            if (
                run is not None
                and run.status == IndexingRunStatus.RUNNING
                and run.attempt_token != token
            ):
                expires_at = _ensure_utc(run.lease_expires_at)
                if expires_at is not None and expires_at > now:
                    raise IndexingAttemptConflict("another worker owns this indexing lease")
            if run is None:
                run = DocumentIndexingRun(
                    generation_id=gid,
                    document_version_id=doc_version_id,
                    canonical_sha256=key.canonical_sha256,
                    indexing_identity=key.indexing_identity,
                    indexing_identity_hash=key.identity_hash,
                    status=IndexingRunStatus.RUNNING,
                    attempt_token=token,
                    worker_id=worker_id,
                    lease_expires_at=lease_expiry,
                )
                session.add(run)
            else:
                run.status = IndexingRunStatus.RUNNING
                run.attempt_token = token
                run.worker_id = worker_id
                run.lease_expires_at = lease_expiry
                run.artifact_prefix = None
                run.manifest_key = None
                run.manifest_sha256 = None
                run.qdrant_collection = None
                run.error_code = None
            session.flush()
            return {"run": _run_row(run), "claimed": True}

    def heartbeat_indexing(
        self,
        run_id: UUID | str,
        attempt_token: UUID | str,
        *,
        worker_id: str,
        lease_seconds: int,
    ) -> None:
        if lease_seconds < 3:
            raise ValueError("lease must be at least three seconds")
        expiry = datetime.now(UTC) + timedelta(seconds=lease_seconds)
        with self.session_factory.begin() as session:
            result = session.execute(
                update(DocumentIndexingRun)
                .where(
                    DocumentIndexingRun.id == _uuid(run_id),
                    DocumentIndexingRun.attempt_token == _uuid(attempt_token),
                    DocumentIndexingRun.worker_id == worker_id,
                    DocumentIndexingRun.status == IndexingRunStatus.RUNNING,
                )
                .values(lease_expires_at=expiry)
            )
            if result.rowcount != 1:
                raise IndexingFencingError("worker cannot renew this indexing lease")

    def requeue_expired_indexing(
        self, generation_id: UUID | str | None = None
    ) -> list[UUID]:
        now = datetime.now(UTC)
        with self.session_factory.begin() as session:
            conditions = [
                DocumentIndexingRun.status == IndexingRunStatus.RUNNING,
                DocumentIndexingRun.lease_expires_at.is_not(None),
                DocumentIndexingRun.lease_expires_at < now,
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
                run.status = IndexingRunStatus.FAILED
                run.error_code = "LEASE_EXPIRED"
                run.lease_expires_at = None
            session.flush()
            return [run.id for run in runs]

    def complete_indexing(
        self,
        run_id: UUID | str,
        attempt_token: UUID | str,
        *,
        artifact_manifest_key: str,
        artifact_manifest_sha256: str,
        qdrant_collection: str | None = None,
    ) -> dict:
        if not isinstance(artifact_manifest_key, str) or not artifact_manifest_key.strip():
            raise ValueError("artifact manifest key required")
        clean_key = artifact_manifest_key.strip()
        clean_sha = _validate_sha256(artifact_manifest_sha256)
        prefix = clean_key.rsplit("/", 1)[0] if "/" in clean_key else ""
        rid = _uuid(run_id)
        token = _uuid(attempt_token)
        with self.session_factory.begin() as session:
            result = session.execute(
                update(DocumentIndexingRun)
                .where(
                    DocumentIndexingRun.id == rid,
                    DocumentIndexingRun.attempt_token == token,
                    DocumentIndexingRun.status == IndexingRunStatus.RUNNING,
                )
                .values(
                    status=IndexingRunStatus.VERIFIED,
                    artifact_prefix=prefix,
                    manifest_key=clean_key,
                    manifest_sha256=clean_sha,
                    qdrant_collection=qdrant_collection,
                    lease_expires_at=None,
                    error_code=None,
                )
            )
            if result.rowcount != 1:
                raise IndexingFencingError("stale attempt cannot complete indexing run")
            run = session.get(DocumentIndexingRun, rid)
            if run is None:
                raise IndexingGenerationError("indexing run disappeared")
            return _run_row(run)

    def fail_indexing(
        self,
        run_id: UUID | str,
        attempt_token: UUID | str,
        *,
        error_code: str,
    ) -> None:
        if not isinstance(error_code, str) or not error_code.strip():
            raise ValueError("bounded error code required")
        bounded_code = error_code.strip()[:64]
        with self.session_factory.begin() as session:
            result = session.execute(
                update(DocumentIndexingRun)
                .where(
                    DocumentIndexingRun.id == _uuid(run_id),
                    DocumentIndexingRun.attempt_token == _uuid(attempt_token),
                    DocumentIndexingRun.status == IndexingRunStatus.RUNNING,
                )
                .values(
                    status=IndexingRunStatus.FAILED,
                    error_code=bounded_code,
                    lease_expires_at=None,
                )
            )
            if result.rowcount != 1:
                raise IndexingFencingError("stale attempt cannot fail indexing run")

    def verified_run(
        self, generation_id: UUID | str, key: IndexingKey
    ) -> dict | None:
        with self.session_factory() as session:
            value = session.scalar(
                select(DocumentIndexingRun).where(
                    DocumentIndexingRun.generation_id == _uuid(generation_id),
                    DocumentIndexingRun.document_version_id == _uuid(key.document_version_id),
                    DocumentIndexingRun.canonical_sha256 == key.canonical_sha256,
                    DocumentIndexingRun.indexing_identity_hash == key.identity_hash,
                    DocumentIndexingRun.status == IndexingRunStatus.VERIFIED,
                )
            )
            return _run_row(value) if value is not None else None

    def version_generations(self, document_version_ids) -> dict[str, str]:
        """Retrieval generation holding each READY version's served points."""
        ids = [_uuid(v) for v in document_version_ids]
        if not ids:
            return {}
        with self.session_factory() as session:
            rows = session.execute(
                select(
                    IndexedDocumentVersion.document_version_id,
                    DocumentIndexingRun.generation_id,
                )
                .join(
                    DocumentIndexingRun,
                    DocumentIndexingRun.id == IndexedDocumentVersion.indexing_run_id,
                )
                .where(
                    IndexedDocumentVersion.document_version_id.in_(ids),
                    IndexedDocumentVersion.status == IndexStatus.READY,
                )
            ).all()
        return {str(vid): str(gid) for vid, gid in rows}

    def served_generation_ids(self) -> set[str]:
        """Generations that still hold points of a READY version."""
        with self.session_factory() as session:
            return {str(run.generation_id) for _, run in _served_runs(session)}

    def expected_keys_for(self, generation_id: UUID | str) -> list[IndexingKey]:
        """Coverage gate keys: every served version, at its served canonical digest.

        The key takes the target's identity when the target has a run for that
        version and digest, else the served run's identity, so a version the target
        never indexed is always reported missing.
        """
        gid = _uuid(generation_id)
        keys: list[IndexingKey] = []
        with self.session_factory() as session:
            for version, current in _served_runs(session):
                target = session.scalar(
                    select(DocumentIndexingRun)
                    .where(
                        DocumentIndexingRun.generation_id == gid,
                        DocumentIndexingRun.document_version_id
                        == version.document_version_id,
                        DocumentIndexingRun.canonical_sha256 == current.canonical_sha256,
                        DocumentIndexingRun.status == IndexingRunStatus.VERIFIED,
                    )
                    .limit(1)
                )
                source = target if target is not None else current
                keys.append(
                    IndexingKey(
                        str(version.document_version_id),
                        current.canonical_sha256,
                        dict(source.indexing_identity or {}),
                    )
                )
        return keys

    def building_generations(self) -> list[dict]:
        with self.session_factory() as session:
            rows = session.scalars(
                select(RetrievalGeneration)
                .where(RetrievalGeneration.status == GenerationStatus.BUILDING)
                .order_by(RetrievalGeneration.created_at)
            ).all()
            return [_generation_row(row) for row in rows]

    def activate_generation(
        self,
        generation_id: UUID | str,
        expected_keys: list[IndexingKey],
        *,
        retire_generation_id: UUID | str | None = None,
    ) -> dict:
        if not expected_keys:
            raise ValueError("coverage gate requires expected indexing keys")
        expected = {
            (
                _uuid(key.document_version_id),
                key.canonical_sha256,
                key.identity_hash,
            )
            for key in expected_keys
        }
        if len(expected) != len(expected_keys):
            raise ValueError("duplicate expected indexing keys")
        gid = _uuid(generation_id)
        with self.session_factory.begin() as session:
            generation = session.get(RetrievalGeneration, gid, with_for_update=True)
            if generation is None or generation.status == GenerationStatus.ACTIVE:
                raise IndexingGenerationError(
                    "target generation must be BUILDING or RETIRED before activation"
                )
            verified = session.scalars(
                select(DocumentIndexingRun).where(
                    DocumentIndexingRun.generation_id == gid,
                    DocumentIndexingRun.status == IndexingRunStatus.VERIFIED,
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
                raise IndexingCoverageError(
                    f"generation coverage incomplete: {len(missing)} missing runs"
                )
            session.execute(
                update(RetrievalGeneration)
                .where(RetrievalGeneration.status == GenerationStatus.ACTIVE)
                .values(status=GenerationStatus.RETIRED)
            )
            if retire_generation_id is not None:
                source = session.get(
                    RetrievalGeneration, _uuid(retire_generation_id), with_for_update=True
                )
                if source is None or source.id == gid:
                    raise IndexingGenerationError("invalid source generation retirement")
                source.status = GenerationStatus.RETIRED
            generation.status = GenerationStatus.ACTIVE
            session.flush()
            _repoint_served_versions(session, gid)
            session.flush()
            return _generation_row(generation)

    def rollback_generation(
        self, target_generation_id: UUID | str | None = None
    ) -> dict:
        """Atomically reactivate a prior RETIRED generation without losing artifacts."""
        with self.session_factory.begin() as session:
            if target_generation_id is not None:
                target = session.get(
                    RetrievalGeneration,
                    _uuid(target_generation_id),
                    with_for_update=True,
                )
            else:
                target = session.scalar(
                    select(RetrievalGeneration)
                    .where(RetrievalGeneration.status == GenerationStatus.RETIRED)
                    .order_by(
                        RetrievalGeneration.updated_at.desc(),
                        RetrievalGeneration.created_at.desc(),
                    )
                    .with_for_update()
                )
            if target is None or target.status != GenerationStatus.RETIRED:
                raise IndexingGenerationError(
                    "rollback requires an existing RETIRED generation"
                )
            has_verified = session.scalar(
                select(DocumentIndexingRun.id)
                .where(
                    DocumentIndexingRun.generation_id == target.id,
                    DocumentIndexingRun.status == IndexingRunStatus.VERIFIED,
                )
                .limit(1)
            )
            if has_verified is None:
                raise IndexingCoverageError(
                    "cannot rollback to a generation with no verified indexing runs"
                )
            session.execute(
                update(RetrievalGeneration)
                .where(RetrievalGeneration.status == GenerationStatus.ACTIVE)
                .values(status=GenerationStatus.RETIRED)
            )
            target.status = GenerationStatus.ACTIVE
            session.flush()
            _repoint_served_versions(session, target.id)
            session.flush()
            return _generation_row(target)

    def mark_deleted(self, document_version_ids: list[UUID | str]) -> int:
        if not document_version_ids:
            return 0
        ids = [_uuid(v) for v in document_version_ids]
        with self.session_factory.begin() as session:
            result = session.execute(
                update(DocumentIndexingRun)
                .where(DocumentIndexingRun.document_version_id.in_(ids))
                .values(
                    status=IndexingRunStatus.DELETED,
                    lease_expires_at=None,
                )
            )
            return int(result.rowcount or 0)

    def status_counts(self, generation_id: UUID | str) -> dict[str, int]:
        with self.session_factory() as session:
            rows = session.execute(
                select(DocumentIndexingRun.status, func.count())
                .where(DocumentIndexingRun.generation_id == _uuid(generation_id))
                .group_by(DocumentIndexingRun.status)
            ).all()
            return {
                (status.value if isinstance(status, IndexingRunStatus) else str(status)): count
                for status, count in rows
            }
