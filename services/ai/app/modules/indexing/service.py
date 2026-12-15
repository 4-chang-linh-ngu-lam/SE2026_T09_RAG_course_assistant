import re
import shutil
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from rag.retrieval.corpus import load_retriever
from rag.retrieval.retrieval import TextRetriever
from sqlalchemy import and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.common.db import Database
from app.common.errors import AppError
from app.modules.indexing.models import (
    DocumentIndexingRun,
    GenerationStatus,
    IndexedDocumentVersion,
    IndexingRunStatus,
    IndexStatus,
    RetrievalGeneration,
)
from app.modules.tutor.figure_reading import purge_figure_readings
from app.runtime.rag_runtime import RagRuntime


def published_directory(
    root: Path, generation_id: UUID | None, artifact_path: str | None
) -> Path | None:
    try:
        directory = root.resolve(strict=True) / str(generation_id)
        if (
            artifact_path
            and directory == Path(artifact_path)
            and directory.resolve(strict=True) == directory
            and directory.is_dir()
        ):
            return directory
    except (OSError, ValueError):
        pass
    return None


def validate_and_load_generation(
    artifact_root: Path,
    generation_id: UUID,
    source_id: str,
    source_sha256: str,
    *,
    encoder,
    reranker=None,
) -> tuple[Path, TextRetriever]:
    try:
        root = artifact_root.resolve(strict=True)
        directory = root / str(generation_id)
        if directory.resolve(strict=True) != directory:
            raise ValueError("Generation directory must not be an alias")
        retriever, sources, _ = load_retriever(directory, encoder=encoder, reranker=reranker)
        if (
            set(sources) != {source_id}
            or sha256(sources[source_id].encode()).hexdigest() != source_sha256
        ):
            raise ValueError("Corpus source identity mismatch")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise AppError(409) from None
    return directory, retriever


def validate_generation(
    artifact_root: Path, generation_id: UUID, source_id: str, source_sha256: str, *, encoder
) -> Path:
    directory, _ = validate_and_load_generation(
        artifact_root, generation_id, source_id, source_sha256, encoder=encoder
    )
    return directory


def publish_generation(
    session: Session,
    *,
    artifact_root: Path,
    document_version_id: UUID,
    generation_id: UUID,
    source_id: str,
    source_sha256: str,
    expected_generation_id: UUID | None,
    encoder,
    reranker=None,
    storage_backend: str = "local",
    artifact_manifest_key: str | None = None,
    artifact_manifest_sha256: str | None = None,
    indexing_run_id: UUID | None = None,
    validated_directory: Path | None = None,
) -> TextRetriever:
    """Verify the immutable artifacts, then atomically replace the active pointer."""
    if storage_backend == "s3":
        if validated_directory is None or not artifact_manifest_key or not artifact_manifest_sha256:
            raise AppError(409)
        try:
            retriever, sources, _ = load_retriever(
                validated_directory, encoder=encoder, reranker=reranker
            )
            if (
                set(sources) != {source_id}
                or sha256(sources[source_id].encode()).hexdigest() != source_sha256
            ):
                raise ValueError("Corpus source identity mismatch")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise AppError(409) from None
        path_value = None
    else:
        path, retriever = validate_and_load_generation(
            artifact_root,
            generation_id,
            source_id,
            source_sha256,
            encoder=encoder,
            reranker=reranker,
        )
        path_value = str(path)
    model = IndexedDocumentVersion
    values = {
        "status": IndexStatus.READY,
        "corpus_generation_id": generation_id,
        "indexing_run_id": indexing_run_id,
        "storage_backend": storage_backend,
        "artifact_path": path_value,
        "artifact_manifest_key": artifact_manifest_key if storage_backend == "s3" else None,
        "artifact_manifest_sha256": artifact_manifest_sha256 if storage_backend == "s3" else None,
        "error_code": None,
        "retry_after": None,
        "build_attempts": 0,
    }
    same_generation = model.corpus_generation_id == generation_id
    if expected_generation_id is None:
        incoming = insert(model).values(
            document_version_id=document_version_id, source_sha256=source_sha256, **values
        )
        statement = incoming.on_conflict_do_update(
            index_elements=[model.document_version_id],
            set_={
                **values,
                "source_sha256": source_sha256,
                "updated_at": incoming.excluded.updated_at,
            },
            where=or_(
                model.corpus_generation_id.is_(None),
                and_(model.source_sha256 == source_sha256, same_generation),
            ),
        )
    else:
        statement = (
            update(model)
            .where(
                model.document_version_id == document_version_id,
                or_(model.corpus_generation_id == expected_generation_id, same_generation),
            )
            .values(source_sha256=source_sha256, **values)
        )
    published = session.scalar(statement.returning(model.document_version_id))
    if published is None:
        raise AppError(409)
    return retriever


REBUILD_NEEDED_ERROR_CODES = (
    "INDEX_UNCONFIGURED",
    "INDEX_NEEDS_REBUILD",
    "INDEX_BUILD_FAILED",
    "INDEX_RETRIEVER_ERROR",
)


def record_failed_build(
    session: Session,
    document_version_id: UUID,
    source_sha256: str,
    *,
    document_id: UUID | None = None,
    retry_after_seconds: int = 60,
) -> None:
    # A failed build may never overwrite an available publication.
    model = IndexedDocumentVersion
    now = datetime.now(UTC)
    retry_at = now + timedelta(seconds=max(0, retry_after_seconds))
    incoming = insert(model).values(
        document_version_id=document_version_id,
        source_sha256=source_sha256,
        document_id=document_id,
        status=IndexStatus.FAILED,
        error_code="INDEX_BUILD_FAILED",
        retry_after=retry_at,
    )
    set_values: dict = {
        "status": IndexStatus.FAILED,
        "corpus_generation_id": None,
        "indexing_run_id": None,
        "storage_backend": "local",
        "artifact_path": None,
        "artifact_manifest_key": None,
        "artifact_manifest_sha256": None,
        "source_sha256": source_sha256,
        "error_code": "INDEX_BUILD_FAILED",
        "retry_after": retry_at,
        "updated_at": incoming.excluded.updated_at,
    }
    if document_id is not None:
        set_values["document_id"] = document_id
    session.execute(
        incoming.on_conflict_do_update(
            index_elements=[model.document_version_id],
            set_=set_values,
            where=model.corpus_generation_id.is_(None),
        )
    )


def record_rebuild_needed(
    session: Session,
    document_version_id: UUID,
    source_sha256: str,
    *,
    document_id: UUID,
    error_code: str = "INDEX_NEEDS_REBUILD",
    overwrite_ready: bool = False,
) -> None:
    model = IndexedDocumentVersion
    incoming = insert(model).values(
        document_version_id=document_version_id,
        source_sha256=source_sha256,
        document_id=document_id,
        status=IndexStatus.FAILED,
        corpus_generation_id=None,
        artifact_path=None,
        error_code=error_code,
    )
    set_values = {
        "document_id": document_id,
        "status": IndexStatus.FAILED,
        "corpus_generation_id": None,
        "indexing_run_id": None,
        "storage_backend": "local",
        "artifact_path": None,
        "artifact_manifest_key": None,
        "artifact_manifest_sha256": None,
        "error_code": error_code,
        "source_sha256": source_sha256,
        "updated_at": incoming.excluded.updated_at,
    }
    stmt = (
        incoming.on_conflict_do_update(
            index_elements=[model.document_version_id],
            set_=set_values,
        )
        if overwrite_ready
        else incoming.on_conflict_do_update(
            index_elements=[model.document_version_id],
            set_=set_values,
            where=model.corpus_generation_id.is_(None),
        )
    )
    session.execute(stmt)


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def request_build(
    session: Session,
    document_version_id: UUID,
    *,
    document_id: UUID,
    canonical_sha256: str | None = None,
    error_code: str = "INDEX_NEEDS_REBUILD",
    only_if_missing: bool = False,
) -> None:
    """Queue a build of the version for ai-worker (``POST /index/build``).

    A version with no row gets a FAILED row (nothing to serve yet). An existing row,
    READY included, only gets ``build_requested_at``: a READY index keeps serving until
    the worker publishes the next generation. ``retry_after`` is left alone, since it may
    be the lease of a build in progress; that build does not clear the newer request,
    so the worker builds again once it finishes. ``only_if_missing`` queues versions
    that have no row at all and leaves every other row as it is.
    """
    model = IndexedDocumentVersion
    now = datetime.now(UTC)
    placeholder = (
        canonical_sha256
        if isinstance(canonical_sha256, str) and _SHA256_RE.fullmatch(canonical_sha256)
        else "0" * 64
    )
    incoming = insert(model).values(
        document_version_id=document_version_id,
        document_id=document_id,
        source_sha256=placeholder,
        status=IndexStatus.FAILED,
        corpus_generation_id=None,
        artifact_path=None,
        error_code=error_code,
        build_requested_at=now,
    )
    if only_if_missing:
        statement = incoming.on_conflict_do_nothing(index_elements=[model.document_version_id])
    else:
        statement = incoming.on_conflict_do_update(
            index_elements=[model.document_version_id],
            set_={
                "document_id": document_id,
                "build_requested_at": now,
                "build_attempts": 0,
            },
        )
    session.execute(statement)


def mark_generation_needs_rebuild(
    session: Session,
    document_version_id: UUID,
    expected_generation_id: UUID,
    *,
    document_id: UUID,
    error_code: str = "INDEX_NEEDS_REBUILD",
) -> None:
    model = IndexedDocumentVersion
    session.execute(
        update(model)
        .where(
            model.document_version_id == document_version_id,
            model.corpus_generation_id == expected_generation_id,
        )
        .values(
            status=IndexStatus.FAILED,
            document_id=document_id,
            retry_after=None,
            corpus_generation_id=None,
            artifact_path=None,
            error_code=error_code,
            build_requested_at=datetime.now(UTC),
            build_attempts=0,
        )
    )


def claim_rebuild(
    database: Database, lease_seconds: int
) -> tuple[UUID, UUID, datetime, datetime | None] | None:
    """Lease the next version to build: requested builds first, then failed ones.

    Returns ``(document_id, document_version_id, lease, build_requested_at)``. The
    lease is written to ``retry_after``, so no other worker claims the row before it
    expires; ``build_requested_at`` lets the finisher clear only the request it served.
    """
    model = IndexedDocumentVersion
    now = datetime.now(UTC)
    with database.SessionLocal.begin() as session:
        row = session.scalar(
            select(model)
            .where(
                or_(
                    model.build_requested_at.is_not(None),
                    and_(
                        model.status == IndexStatus.FAILED,
                        model.error_code.in_(REBUILD_NEEDED_ERROR_CODES),
                    ),
                ),
                model.document_id.is_not(None),
                or_(model.retry_after.is_(None), model.retry_after <= now),
            )
            .order_by(
                model.build_requested_at.asc().nulls_last(),
                model.updated_at,
                model.document_version_id,
            )
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if row is None:
            return None
        row.retry_after = now + timedelta(seconds=lease_seconds)
        return row.document_id, row.document_version_id, row.retry_after, row.build_requested_at


def _clear_build_request(session: Session, version_id: UUID, requested_at: datetime | None) -> None:
    # A request that arrived while this build ran has a later timestamp and stays set.
    if requested_at is None:
        return
    model = IndexedDocumentVersion
    session.execute(
        update(model)
        .where(
            model.document_version_id == version_id,
            model.build_requested_at == requested_at,
        )
        .values(build_requested_at=None)
    )


def _utc_comparable(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=None) if value.tzinfo is not None else value


def renew_build_lease(
    database: Database,
    version_id: UUID,
    current_lease: datetime,
    lease_seconds: int,
) -> datetime | None:
    """Extend ``retry_after`` while this worker still holds ``current_lease``."""
    model = IndexedDocumentVersion
    new_lease = datetime.now(UTC) + timedelta(seconds=lease_seconds)
    with database.SessionLocal.begin() as session:
        updated = session.scalar(
            update(model)
            .where(
                model.document_version_id == version_id,
                model.retry_after == current_lease,
            )
            .values(retry_after=new_lease)
            .returning(model.retry_after)
        )
    return updated


def record_build_attempt_failure(
    database: Database,
    version_id: UUID,
    current_lease: datetime | None,
    *,
    requested_at: datetime | None = None,
    max_attempts: int = 5,
    base_backoff_seconds: int = 60,
    max_backoff_seconds: int = 3600,
    permanent: bool = False,
    error_code: str = "INDEX_BUILD_FAILED",
) -> bool:
    """Record a failed claimed build attempt with exponential backoff or terminal exhaustion.

    Returns ``True`` when retries are exhausted (or the failure is permanent) and the
    pending request has been cleared; returns ``False`` when another retry is scheduled.
    Never overwrites an existing READY publication.
    """
    model = IndexedDocumentVersion
    now = datetime.now(UTC)
    with database.SessionLocal.begin() as session:
        row = session.scalar(
            select(model).where(model.document_version_id == version_id).with_for_update()
        )
        if row is None:
            return False
        if (
            current_lease is not None
            and row.retry_after is not None
            and _utc_comparable(row.retry_after) != _utc_comparable(current_lease)
        ):
            return False
        attempts = (row.build_attempts or 0) + 1
        row.build_attempts = attempts
        exhausted = permanent or attempts >= max(1, max_attempts)
        if exhausted:
            if row.status == IndexStatus.FAILED:
                row.error_code = error_code if permanent else "INDEX_BUILD_EXHAUSTED"
            row.retry_after = None
            _clear_build_request(session, version_id, requested_at)
            return True
        delay = min(max_backoff_seconds, base_backoff_seconds * (2 ** (attempts - 1)))
        if row.status == IndexStatus.FAILED:
            row.error_code = error_code
        row.retry_after = now + timedelta(seconds=max(0, delay))
        return False


def complete_build(
    database: Database, version_id: UUID, lease: datetime, requested_at: datetime | None
) -> None:
    """The claimed build published or found the index already current."""
    model = IndexedDocumentVersion
    with database.SessionLocal.begin() as session:
        _clear_build_request(session, version_id, requested_at)
        # "already_ready" keeps the READY row, which still carries the lease.
        session.execute(
            update(model)
            .where(
                model.document_version_id == version_id,
                model.status == IndexStatus.READY,
                model.retry_after == lease,
            )
            .values(retry_after=None, build_attempts=0)
        )


def finish_unbuildable(
    database: Database,
    version_id: UUID,
    lease: datetime,
    code: str,
    requested_at: datetime | None = None,
) -> None:
    model = IndexedDocumentVersion
    with database.SessionLocal.begin() as session:
        claimed = session.execute(
            update(model)
            .where(
                model.document_version_id == version_id,
                model.retry_after == lease,
            )
            .values(retry_after=None)
            .returning(model.status)
        ).scalar_one_or_none()
        if claimed is None:
            return  # the lease expired and another worker owns the row now
        if claimed == IndexStatus.FAILED:
            session.execute(
                update(model).where(model.document_version_id == version_id).values(error_code=code)
            )
        _clear_build_request(session, version_id, requested_at)


def _newest_mtime(directory: Path) -> float:
    newest = directory.stat().st_mtime
    for path in directory.rglob("*"):
        newest = max(newest, path.stat().st_mtime)
    return newest


def collect_unreferenced_generations(
    database: Database,
    root: Path,
    seen_unreferenced: dict[UUID, float],
    *,
    grace_seconds: float,
    now: float,
) -> int:
    """Delete corpus generation directories no READY pointer uses (QAS-10 housekeeping).

    A directory is removed only when (1) its name is a generation UUID, (2) no
    ``indexed_document_versions`` row points at it, (3) nothing in it changed for
    ``grace_seconds`` (an in-flight build keeps writing, so it is never touched),
    and (4) it was already unreferenced on an earlier pass at least
    ``grace_seconds`` ago (a just-replaced generation stays until requests that
    read the old pointer are done). Retrievers keep vectors in memory, so cached
    ones keep serving after deletion. Returns the number of directories removed.
    """
    try:
        resolved = root.resolve(strict=True)
        entries = [entry for entry in resolved.iterdir() if entry.is_dir()]
    except OSError:
        return 0
    candidates: dict[UUID, Path] = {}
    for entry in entries:
        try:
            generation = UUID(entry.name)
        except ValueError:
            continue
        if str(generation) == entry.name:
            candidates[generation] = entry
    if not candidates:
        seen_unreferenced.clear()
        return 0
    model = IndexedDocumentVersion
    with database.SessionLocal() as session:
        referenced = set(
            session.scalars(
                select(model.corpus_generation_id).where(model.corpus_generation_id.is_not(None))
            )
        )
    for generation in list(seen_unreferenced):
        if generation in referenced or generation not in candidates:
            seen_unreferenced.pop(generation)
    removed = 0
    for generation, directory in candidates.items():
        if generation in referenced:
            continue
        first_seen = seen_unreferenced.setdefault(generation, now)
        try:
            idle = now - _newest_mtime(directory)
        except OSError:
            continue
        if idle < grace_seconds or now - first_seen < grace_seconds:
            continue
        try:
            shutil.rmtree(directory)
        except OSError:
            continue
        seen_unreferenced.pop(generation, None)
        removed += 1
    return removed


def invalidate_grants(session: Session, runtime: RagRuntime, document_version_id: UUID) -> None:
    from app.modules.tutor.canonical_fallback import clear_canonical_term_cache

    # Authorization is fetched per operation; only derived corpus objects are cached.
    runtime.evict_canonical_records(document_version_id)
    clear_canonical_term_cache()
    index = session.get(IndexedDocumentVersion, document_version_id)
    if index is not None and index.corpus_generation_id is not None:
        runtime.evict_retriever(index.corpus_generation_id)


def _cleanup_local_bundle_cache(
    session: Session,
    runtime: RagRuntime,
    document_version_id: UUID,
    manifest_shas: set[str],
    local_dir: Path | None = None,
    local_generation_id: UUID | None = None,
) -> None:
    if manifest_shas:
        cache_root = (
            runtime.bundle_cache_root()
            if hasattr(runtime, "bundle_cache_root")
            else getattr(runtime.settings, "ai_index_root", None)
        )
        if cache_root is not None:
            used_by_runs = set(
                session.scalars(
                    select(DocumentIndexingRun.manifest_sha256).where(
                        DocumentIndexingRun.document_version_id != document_version_id,
                        DocumentIndexingRun.status != IndexingRunStatus.DELETED.value,
                        DocumentIndexingRun.manifest_sha256.in_(manifest_shas),
                    )
                ).all()
            )
            used_by_versions = set(
                session.scalars(
                    select(IndexedDocumentVersion.artifact_manifest_sha256).where(
                        IndexedDocumentVersion.document_version_id != document_version_id,
                        IndexedDocumentVersion.status == IndexStatus.READY,
                        IndexedDocumentVersion.artifact_manifest_sha256.in_(manifest_shas),
                    )
                ).all()
            )
            in_use = {s for s in (used_by_runs | used_by_versions) if s}
            bundles_dir = Path(cache_root).resolve() / "bundles"
            for sha in manifest_shas - in_use:
                if sha and _SHA256_RE.fullmatch(sha):
                    shutil.rmtree(bundles_dir / sha, ignore_errors=True)
    if local_dir is not None and local_generation_id is not None:
        other = session.scalar(
            select(IndexedDocumentVersion.document_version_id)
            .where(
                IndexedDocumentVersion.document_version_id != document_version_id,
                IndexedDocumentVersion.corpus_generation_id == local_generation_id,
            )
            .limit(1)
        )
        if other is None:
            shutil.rmtree(local_dir, ignore_errors=True)


def mark_version_deleted(
    session: Session, runtime: RagRuntime, document_version_id: UUID
) -> dict[str, int]:
    """Idempotently mark runs DELETED and clean Qdrant, S3, and cached retrievers."""
    invalidate_grants(session, runtime, document_version_id)
    runtime.clear_index_needs_rebuild(document_version_id)
    # Figure readings are derived from the document (BUSINESS_RULES C7): they go with it.
    purge_figure_readings(session, document_version_id)

    index = session.get(IndexedDocumentVersion, document_version_id)
    runs = session.scalars(
        select(DocumentIndexingRun).where(
            DocumentIndexingRun.document_version_id == document_version_id
        )
    ).all()
    active_gen_ids = list(
        session.scalars(
            select(RetrievalGeneration.id).where(
                RetrievalGeneration.status == GenerationStatus.ACTIVE.value
            )
        ).all()
    )

    gen_ids: set[UUID] = set(active_gen_ids)
    prefixes: set[str] = set()
    manifest_shas: set[str] = set()
    local_dir: Path | None = None
    local_gen_id: UUID | None = None

    if index is not None:
        if index.corpus_generation_id is not None:
            gen_ids.add(index.corpus_generation_id)
            local_gen_id = index.corpus_generation_id
            if (
                index.storage_backend == "local"
                and getattr(runtime.settings, "ai_index_root", None) is not None
            ):
                local_dir = published_directory(
                    runtime.settings.ai_index_root,
                    index.corpus_generation_id,
                    index.artifact_path,
                )
        if index.artifact_manifest_key and "/" in index.artifact_manifest_key:
            prefixes.add(index.artifact_manifest_key.rsplit("/", 1)[0].strip("/"))
        if index.artifact_manifest_sha256:
            manifest_shas.add(index.artifact_manifest_sha256)

    for run in runs:
        gen_ids.add(run.generation_id)
        if run.artifact_prefix:
            prefixes.add(run.artifact_prefix.strip("/"))
        elif run.manifest_key and "/" in run.manifest_key:
            prefixes.add(run.manifest_key.rsplit("/", 1)[0].strip("/"))
        if run.manifest_sha256:
            manifest_shas.add(run.manifest_sha256)

    for gid in gen_ids:
        runtime.evict_retriever(gid)

    now = datetime.now(UTC)
    runs_marked = 0
    for run in runs:
        if run.status != IndexingRunStatus.DELETED.value:
            run.status = IndexingRunStatus.DELETED.value
            run.lease_expires_at = None
            run.updated_at = now
            runs_marked += 1

    qdrant_deleted = 0
    qdrant = runtime.qdrant_index() if hasattr(runtime, "qdrant_index") else None
    if qdrant is not None:
        for gid in sorted(gen_ids, key=str):
            try:
                qdrant_deleted += int(
                    qdrant.delete_version(
                        generation_id=gid,
                        document_version_id=str(document_version_id),
                    )
                )
            except Exception as exc:
                raise AppError(503) from exc

    s3_deleted = 0
    s3_deferred = False
    store = runtime.corpus_store() if hasattr(runtime, "corpus_store") else None
    if store is not None and prefixes:
        storage = store.storage
        can_purge = (not storage.read_only) and {"list", "delete"}.issubset(
            storage.capabilities
        )
        if can_purge:
            for prefix in sorted(prefixes):
                clean = prefix.strip("/")
                if not clean:
                    continue
                try:
                    for obj in storage.list(clean):
                        key = obj.get("Key")
                        if isinstance(key, str) and (
                            key == clean or key.startswith(clean + "/")
                        ):
                            storage.delete(key)
                            s3_deleted += 1
                except Exception as exc:
                    raise AppError(503) from exc
            for run in runs:
                run.artifact_prefix = None
                run.manifest_key = None
                run.manifest_sha256 = None
        else:
            s3_deferred = True
    else:
        for run in runs:
            run.artifact_prefix = None
            run.manifest_key = None
            run.manifest_sha256 = None

    _cleanup_local_bundle_cache(
        session,
        runtime,
        document_version_id,
        manifest_shas,
        local_dir=local_dir,
        local_generation_id=local_gen_id,
    )

    if index is not None:
        index.status = IndexStatus.FAILED
        index.corpus_generation_id = None
        index.indexing_run_id = None
        index.storage_backend = "local"
        index.artifact_path = None
        index.artifact_manifest_key = None
        index.artifact_manifest_sha256 = None
        index.error_code = "DOCUMENT_DELETED"
        index.build_requested_at = None
        index.retry_after = None
        index.updated_at = now

    metrics = getattr(runtime, "metrics", None)
    if metrics is not None and hasattr(metrics, "record_event"):
        metrics.record_event("delete_completed")

    return {
        "runs_deleted": runs_marked,
        "qdrant_points_deleted": qdrant_deleted,
        "s3_objects_deleted": s3_deleted,
        "s3_deferred": int(s3_deferred),
    }


def purge_deleted_run_artifacts(database: Database, runtime: RagRuntime) -> dict[str, int]:
    """Purge deferred S3/Qdrant/local artifacts left by read-only API delete calls."""
    if not hasattr(database, "SessionLocal"):
        return {"runs_purged": 0, "qdrant_points_deleted": 0, "s3_objects_deleted": 0}
    runs_purged = 0
    qdrant_deleted = 0
    s3_deleted = 0
    store = runtime.corpus_store() if hasattr(runtime, "corpus_store") else None
    qdrant = runtime.qdrant_index() if hasattr(runtime, "qdrant_index") else None
    can_purge_s3 = (
        store is not None
        and not store.storage.read_only
        and {"list", "delete"}.issubset(store.storage.capabilities)
    )
    with database.SessionLocal.begin() as session:
        rows = session.scalars(
            select(DocumentIndexingRun).where(
                DocumentIndexingRun.status == IndexingRunStatus.DELETED.value,
                or_(
                    DocumentIndexingRun.artifact_prefix.is_not(None),
                    DocumentIndexingRun.manifest_key.is_not(None),
                    DocumentIndexingRun.manifest_sha256.is_not(None),
                ),
            )
        ).all()
        for run in rows:
            prefix = (
                run.artifact_prefix
                or (
                    run.manifest_key.rsplit("/", 1)[0]
                    if run.manifest_key and "/" in run.manifest_key
                    else None
                )
            )
            if prefix and store is not None and not can_purge_s3:
                continue
            if qdrant is not None:
                qdrant_deleted += int(
                    qdrant.delete_version(
                        generation_id=run.generation_id,
                        document_version_id=str(run.document_version_id),
                    )
                )
            if prefix and can_purge_s3 and store is not None:
                clean = prefix.strip("/")
                if clean:
                    for obj in store.storage.list(clean):
                        key = obj.get("Key")
                        if isinstance(key, str) and (
                            key == clean or key.startswith(clean + "/")
                        ):
                            store.storage.delete(key)
                            s3_deleted += 1
            if run.manifest_sha256:
                _cleanup_local_bundle_cache(
                    session, runtime, run.document_version_id, {run.manifest_sha256}
                )
            run.artifact_prefix = None
            run.manifest_key = None
            run.manifest_sha256 = None
            runs_purged += 1
    return {
        "runs_purged": runs_purged,
        "qdrant_points_deleted": qdrant_deleted,
        "s3_objects_deleted": s3_deleted,
    }
