from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

from rag.indexing.canonical_text import PROJECTION_VERSION
from rag.indexing.rag_corpus import load_index_bundle
from rag.retrieval.corpus import corpus_is_compatible
from rag.retrieval.retrieval import TextRetriever
from sqlalchemy import select

from app.common.db import Database
from app.common.errors import AppError
from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.indexing.models import IndexedDocumentVersion, IndexStatus
from app.modules.indexing.service import mark_generation_needs_rebuild, published_directory
from app.runtime.rag_runtime import RagRuntime

_DEFAULT_LOAD_INDEX_BUNDLE = load_index_bundle
_DEFAULT_CORPUS_IS_COMPATIBLE = corpus_is_compatible


def _published_corpora(
    database: Database, runtime: RagRuntime, snapshot: GrantSnapshot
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
        directory = published_directory(root, generation, artifact_path)
        if directory is None:
            _mark_incompatible(database, runtime, grant, generation)
            continue
        yield grant, generation, directory


def _mark_incompatible(
    database: Database,
    runtime: RagRuntime,
    grant: ActiveGrant,
    generation: UUID,
    *,
    reason: str = "INDEX_NEEDS_REBUILD",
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


def active_corpora(
    database: Database, runtime: RagRuntime, snapshot: GrantSnapshot
) -> Iterator[tuple[ActiveGrant, TextRetriever]]:
    published = list(_published_corpora(database, runtime, snapshot))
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
        if not corpus_is_compatible(
            directory, encoder=encoder, projection_version=PROJECTION_VERSION
        ):
            # Built by an older chunker or different encoder: serve this grant
            # from Canonical fallback while marking it for rebuild (no 503).
            _mark_incompatible(database, runtime, grant, generation)
            continue
        try:
            retriever = runtime.retriever(generation, directory, encoder=encoder)
            if {child["source_id"] for child in retriever.children.values()} != {grant.source_id}:
                raise ValueError("Active grant differs from the published source")
        except (OSError, ValueError, KeyError):
            _mark_incompatible(database, runtime, grant, generation)
            continue
        runtime.clear_index_needs_rebuild(grant.document_version_id)
        yield grant, retriever


def active_source_texts(
    database: Database, runtime: RagRuntime, snapshot: GrantSnapshot
) -> Iterator[tuple[ActiveGrant, str]]:
    """Read the exact normalized text for granted, published sources."""
    for grant, generation, directory in _published_corpora(database, runtime, snapshot):
        should_check = (
            load_index_bundle is _DEFAULT_LOAD_INDEX_BUNDLE
            or corpus_is_compatible is not _DEFAULT_CORPUS_IS_COMPATIBLE
            or (Path(directory) / "manifest.json").exists()
        )
        if should_check and not corpus_is_compatible(
            directory, projection_version=PROJECTION_VERSION
        ):
            _mark_incompatible(database, runtime, grant, generation)
            continue
        try:
            sources = load_index_bundle(directory)["sources"]
            if set(sources) != {grant.source_id}:
                raise ValueError("Active grant differs from the published source")
        except (OSError, ValueError, KeyError, TypeError):
            raise AppError(503) from None
        yield grant, sources[grant.source_id]
