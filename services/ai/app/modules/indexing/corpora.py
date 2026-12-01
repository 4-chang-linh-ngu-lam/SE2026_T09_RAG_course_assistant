from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

from rag.indexing.rag_corpus import load_index_bundle
from rag.retrieval.corpus import corpus_is_compatible
from rag.retrieval.retrieval import TextRetriever
from sqlalchemy import select

from app.common.db import Database
from app.common.errors import AppError
from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.indexing.models import IndexedDocumentVersion, IndexStatus
from app.modules.indexing.recovery import compatibility_identity, enqueue_index_recovery
from app.modules.indexing.service import mark_generation_needs_rebuild, published_directory
from app.runtime.rag_runtime import RagRuntime


def _published_corpora(
    database: Database,
    runtime: RagRuntime,
    snapshot: GrantSnapshot,
    target_compatibility_id: str | None = None,
) -> Iterator[tuple[ActiveGrant, UUID, Path]]:
    versions = {grant.document_version_id for grant in snapshot.grants}
    if not versions:
        return
    model = IndexedDocumentVersion
    grant_documents = {g.document_version_id: g.document_id for g in snapshot.grants}
    with database.SessionLocal.begin() as session:
        rows = session.scalars(select(model).where(model.document_version_id.in_(versions))).all()
        for row in rows:
            if row.status == IndexStatus.FAILED and row.document_id is None:
                row.document_id = grant_documents[row.document_version_id]
        published = {
            row.document_version_id: (row.corpus_generation_id, row.artifact_path)
            for row in rows
            if row.status == IndexStatus.READY
        }
    if not published:
        return
    root = runtime.settings.ai_index_root
    if root is None:
        return
    for grant in snapshot.grants:
        if grant.document_version_id not in published:
            continue
        generation, artifact_path = published[grant.document_version_id]
        # Document's live scope pins the exact serving generation; a version-only
        # grant must never select a different corpus generation in AI's database.
        if grant.index_ref is not None and grant.index_ref != str(generation):
            _mark_incompatible(
                database,
                runtime,
                grant,
                generation,
                reason="INDEX_REFERENCE_MISMATCH",
                target_compatibility_id=target_compatibility_id,
            )
            continue
        directory = published_directory(root, generation, artifact_path)
        if directory is None:
            _mark_incompatible(
                database,
                runtime,
                grant,
                generation,
                target_compatibility_id=target_compatibility_id,
            )
            continue
        yield grant, generation, directory


def _mark_incompatible(
    database: Database,
    runtime: RagRuntime,
    grant: ActiveGrant,
    generation: UUID,
    *,
    reason: str = "INDEX_NEEDS_REBUILD",
    target_compatibility_id: str | None = None,
) -> None:
    runtime.evict_retriever(generation)
    runtime.mark_index_needs_rebuild(grant.document_version_id, grant.document_id, reason=reason)
    if hasattr(database, "SessionLocal"):
        with database.SessionLocal.begin() as session:
            mark_generation_needs_rebuild(
                session,
                grant.document_version_id,
                generation,
                document_id=grant.document_id,
                error_code=reason,
            )
    if target_compatibility_id:
        enqueue_index_recovery(
            database,
            runtime,
            document_id=grant.document_id,
            version_id=grant.document_version_id,
            expected_index_ref=grant.index_ref,
            target_compatibility_id=target_compatibility_id,
        )


def _schedule_missing_indexes(
    database: Database,
    runtime: RagRuntime,
    snapshot: GrantSnapshot,
    target_compatibility_id: str,
) -> None:
    if (
        runtime.settings.ai_index_root is None
        or not runtime.has_embedding_config()
        or not snapshot.grants
    ):
        return
    version_ids = {grant.document_version_id for grant in snapshot.grants}
    with database.SessionLocal() as session:
        rows = session.scalars(
            select(IndexedDocumentVersion).where(
                IndexedDocumentVersion.document_version_id.in_(version_ids)
            )
        ).all()
        indexes = {row.document_version_id: row for row in rows}
    for grant in snapshot.grants:
        indexed = indexes.get(grant.document_version_id)
        if indexed is None or indexed.status == IndexStatus.FAILED:
            enqueue_index_recovery(
                database,
                runtime,
                document_id=grant.document_id,
                version_id=grant.document_version_id,
                expected_index_ref=grant.index_ref,
                target_compatibility_id=target_compatibility_id,
            )


def active_corpora(
    database: Database, runtime: RagRuntime, snapshot: GrantSnapshot
) -> Iterator[tuple[ActiveGrant, TextRetriever]]:
    target_compatibility_id = (
        compatibility_identity(runtime.settings)
        if runtime.settings.ai_index_root is not None and runtime.has_embedding_config()
        else None
    )
    if target_compatibility_id is not None:
        _schedule_missing_indexes(database, runtime, snapshot, target_compatibility_id)
    published = list(
        _published_corpora(database, runtime, snapshot, target_compatibility_id)
    )
    if not published:
        return
    encoder = runtime.try_encoder()
    if encoder is None:
        for grant, generation, _directory in published:
            runtime.evict_retriever(generation)
            runtime.mark_index_needs_rebuild(
                grant.document_version_id, grant.document_id, reason="INDEX_UNCONFIGURED"
            )
        return
    for grant, generation, directory in published:
        if not corpus_is_compatible(directory, encoder=encoder):
            # Never serve a corpus that differs from the current chunker/encoder.
            # Recovery re-ingests the exact active version through Document's job scope.
            _mark_incompatible(
                database,
                runtime,
                grant,
                generation,
                target_compatibility_id=target_compatibility_id,
            )
            continue
        try:
            retriever = runtime.retriever(generation, directory, encoder=encoder)
            if {child["source_id"] for child in retriever.children.values()} != {grant.source_id}:
                raise ValueError("Active grant differs from the published source")
        except (OSError, ValueError, KeyError):
            _mark_incompatible(
                database,
                runtime,
                grant,
                generation,
                target_compatibility_id=target_compatibility_id,
            )
            continue
        runtime.clear_index_needs_rebuild(grant.document_version_id)
        yield grant, retriever


def active_source_texts(
    database: Database, runtime: RagRuntime, snapshot: GrantSnapshot
) -> Iterator[tuple[ActiveGrant, str]]:
    """Read the exact normalized text for granted, published sources."""
    for grant, _, directory in _published_corpora(database, runtime, snapshot):
        try:
            sources = load_index_bundle(directory)["sources"]
            if set(sources) != {grant.source_id}:
                raise ValueError("Active grant differs from the published source")
        except (OSError, ValueError, KeyError, TypeError):
            raise AppError(503) from None
        yield grant, sources[grant.source_id]
