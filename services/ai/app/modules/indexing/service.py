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
from app.modules.indexing.models import IndexedDocumentVersion, IndexStatus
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
) -> TextRetriever:
    """Verify the immutable artifacts, then atomically replace the active pointer."""
    path, retriever = validate_and_load_generation(
        artifact_root,
        generation_id,
        source_id,
        source_sha256,
        encoder=encoder,
        reranker=reranker,
    )
    model = IndexedDocumentVersion
    values = {
        "status": IndexStatus.READY,
        "corpus_generation_id": generation_id,
        "artifact_path": str(path),
        "error_code": None,
        "retry_after": None,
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
        "artifact_path": None,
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
        "artifact_path": None,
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
        )
    )


def claim_rebuild(database: Database, lease_seconds: int) -> tuple[UUID, UUID, datetime] | None:
    model = IndexedDocumentVersion
    now = datetime.now(UTC)
    with database.SessionLocal.begin() as session:
        row = session.scalar(
            select(model)
            .where(
                model.status == IndexStatus.FAILED,
                model.error_code.in_(REBUILD_NEEDED_ERROR_CODES),
                model.document_id.is_not(None),
                or_(model.retry_after.is_(None), model.retry_after <= now),
            )
            .order_by(model.updated_at, model.document_version_id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if row is None:
            return None
        row.retry_after = now + timedelta(seconds=lease_seconds)
        return row.document_id, row.document_version_id, row.retry_after


def finish_unbuildable(database: Database, version_id: UUID, lease: datetime, code: str) -> None:
    model = IndexedDocumentVersion
    with database.SessionLocal.begin() as session:
        session.execute(
            update(model)
            .where(
                model.document_version_id == version_id,
                model.status == IndexStatus.FAILED,
                model.retry_after == lease,
                model.error_code.in_(REBUILD_NEEDED_ERROR_CODES),
            )
            .values(error_code=code, retry_after=None)
        )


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
    # Authorization is fetched per operation; only derived corpus objects are cached.
    runtime.evict_canonical_records(document_version_id)
    index = session.get(IndexedDocumentVersion, document_version_id)
    if index is not None and index.corpus_generation_id is not None:
        runtime.evict_retriever(index.corpus_generation_id)
