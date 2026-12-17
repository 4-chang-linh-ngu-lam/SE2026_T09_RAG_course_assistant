import inspect
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

from rag.indexing.canonical_text import PROJECTION_VERSION
from rag.indexing.embedding_store import profile_id
from rag.indexing.rag_corpus import load_index_bundle
from rag.retrieval.corpus import corpus_is_compatible
from rag.retrieval.retrieval import TextRetriever
from rag.storage.s3 import StorageError
from sqlalchemy import select

from app.common.db import Database
from app.common.errors import AppError
from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.indexing.generations import IndexingRunRepository
from app.modules.indexing.models import IndexedDocumentVersion, IndexStatus
from app.modules.indexing.service import (
    mark_generation_needs_rebuild,
    published_directory,
    request_build,
)
from app.runtime.rag_runtime import RagRuntime

try:
    from botocore.exceptions import BotoCoreError, ClientError

    _S3_CLIENT_ERRORS: tuple[type[BaseException], ...] = (BotoCoreError, ClientError)
except ImportError:  # pragma: no cover - botocore ships with the S3 extra.
    _S3_CLIENT_ERRORS = ()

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
    with database.SessionLocal() as session:
        rows = session.scalars(select(model).where(model.document_version_id.in_(versions))).all()
    known = {row.document_version_id for row in rows}
    missing = sorted(versions - known)
    needs_doc_id = any(row.status == IndexStatus.FAILED and row.document_id is None for row in rows)
    if missing or needs_doc_id:
        with database.SessionLocal.begin() as session:
            rows = session.scalars(select(model).where(model.document_version_id.in_(versions))).all()
            for row in rows:
                if row.status == IndexStatus.FAILED and row.document_id is None:
                    row.document_id = grant_documents[row.document_version_id]
            known = {row.document_version_id for row in rows}
            # A granted version AI never heard of (its publish event was lost, or arrived
            # while AI was down for good) is queued here, so ai-worker indexes it; until
            # then it is served from Canonical like any unindexed grant.
            for version_id in sorted(versions - known):
                request_build(
                    session,
                    version_id,
                    document_id=grant_documents[version_id],
                    canonical_sha256=snapshot.canonical_sha256(version_id),
                    only_if_missing=True,
                )
    published = {
        row.document_version_id: (
            row.corpus_generation_id,
            row.artifact_path,
            getattr(row, "storage_backend", "local"),
            getattr(row, "artifact_manifest_key", None),
            getattr(row, "artifact_manifest_sha256", None),
        )
        for row in rows
        if row.status == IndexStatus.READY
    }
    if not published:
        return
    root = runtime.settings.ai_index_root
    for grant in snapshot.grants:
        if grant.document_version_id not in published:
            continue
        generation, artifact_path, storage_backend, manifest_key, manifest_sha256 = published[
            grant.document_version_id
        ]
        if storage_backend == "s3" and manifest_key and manifest_sha256:
            try:
                directory = runtime.hydrate_s3_bundle(manifest_key, manifest_sha256)
            except (StorageError, ValueError):
                _mark_incompatible(database, runtime, grant, generation)
                continue
            except (AppError, OSError, RuntimeError, *_S3_CLIENT_ERRORS):
                # Transient S3/cache outage: fall back to canonical without causing a rebuild storm.
                continue
            yield grant, generation, directory
            continue
        if root is None:
            continue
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


def mark_retriever_error(
    database: Database,
    runtime: RagRuntime,
    grant: ActiveGrant,
    *,
    reason: str = "INDEX_RETRIEVER_ERROR",
) -> None:
    generation: UUID | None = None
    if database is not None and hasattr(database, "SessionLocal"):
        with database.SessionLocal() as session:
            row = session.get(IndexedDocumentVersion, grant.document_version_id)
            if (
                row is not None
                and row.status == IndexStatus.READY
                and row.corpus_generation_id is not None
            ):
                generation = row.corpus_generation_id
    if generation is not None:
        _mark_incompatible(database, runtime, grant, generation, reason=reason)
    else:
        runtime.mark_index_needs_rebuild(grant.document_version_id, grant.document_id, reason=reason)


def _call_runtime_retriever(
    runtime: RagRuntime,
    generation: UUID,
    directory: Path,
    *,
    encoder,
    dense_backend=None,
    load_vectors: bool | None = None,
) -> TextRetriever:
    params = inspect.signature(runtime.retriever).parameters
    accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict = {"encoder": encoder}
    if dense_backend is not None and (accepts_kw or "dense_backend" in params):
        kwargs["dense_backend"] = dense_backend
    if load_vectors is not None and (accepts_kw or "load_vectors" in params):
        kwargs["load_vectors"] = load_vectors
    return runtime.retriever(generation, directory, **kwargs)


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
    qdrant = runtime.qdrant_index() if callable(getattr(runtime, "qdrant_index", None)) else None
    # Each version reads the collection of the run that serves it, not only the
    # ACTIVE generation: after a blue/green switch, versions not re-indexed yet
    # keep their dense recall until the switch re-points them.
    version_generations = (
        IndexingRunRepository(database.SessionLocal).version_generations(
            [grant.document_version_id for grant, _, _ in published]
        )
        if qdrant is not None and hasattr(database, "SessionLocal")
        else {}
    )
    encoder_profile = profile_id({"encoder": dict(encoder.identity)}) if qdrant is not None else None
    for grant, generation, directory in published:
        if not corpus_is_compatible(
            directory, encoder=encoder, projection_version=PROJECTION_VERSION
        ):
            # Built by an older chunker or different encoder: serve this grant
            # from Canonical fallback while marking it for rebuild (no 503).
            _mark_incompatible(database, runtime, grant, generation)
            continue
        served_generation = version_generations.get(str(grant.document_version_id))
        dense_backend = (
            qdrant.backend(
                generation_id=served_generation, encoder_profile_id=encoder_profile
            )
            if qdrant is not None and served_generation is not None
            else None
        )
        try:
            retriever = _call_runtime_retriever(
                runtime,
                generation,
                directory,
                encoder=encoder,
                dense_backend=dense_backend,
                load_vectors=False if dense_backend is not None else None,
            )
            if {child["source_id"] for child in retriever.children.values()} != {grant.source_id}:
                raise ValueError("Active grant differs from the published source")
        except (OSError, ValueError, KeyError):
            _mark_incompatible(database, runtime, grant, generation)
            continue
        runtime.clear_index_needs_rebuild(grant.document_version_id)
        yield grant, retriever


def _clear_or_mark_incompatible(
    database: Database,
    runtime: RagRuntime,
    grant: ActiveGrant,
    generation: UUID,
    directory: Path,
) -> bool:
    if not corpus_is_compatible(directory, projection_version=PROJECTION_VERSION):
        _mark_incompatible(database, runtime, grant, generation)
        return False
    return True


def published_compatible_version_ids(
    database: Database, runtime: RagRuntime, snapshot: GrantSnapshot
) -> set[UUID]:
    """Indexed versions with valid chunking/projection manifests; loads zero ONNX models."""
    version_ids: set[UUID] = set()
    for grant, generation, directory in _published_corpora(database, runtime, snapshot):
        if not _clear_or_mark_incompatible(database, runtime, grant, generation, directory):
            continue
        runtime.clear_index_needs_rebuild(grant.document_version_id)
        version_ids.add(grant.document_version_id)
    return version_ids


def active_indexed_children(
    database: Database, runtime: RagRuntime, snapshot: GrantSnapshot
) -> Iterator[tuple[ActiveGrant, list[dict]]]:
    """Read retrieval-eligible chunk dicts from published corpora without loading ONNX models."""
    for grant, generation, directory in _published_corpora(database, runtime, snapshot):
        if not _clear_or_mark_incompatible(database, runtime, grant, generation, directory):
            continue
        cached = (
            runtime.cached_retriever(generation)
            if callable(getattr(runtime, "cached_retriever", None))
            else None
        )
        if cached is not None:
            if {child["source_id"] for child in cached.children.values()} != {grant.source_id}:
                _mark_incompatible(database, runtime, grant, generation)
                continue
            runtime.clear_index_needs_rebuild(grant.document_version_id)
            yield grant, [
                child for child in cached.children.values() if child["retrieval_eligible"]
            ]
            continue
        try:
            bundles = load_index_bundle(directory)["bundles"]
            children = [
                child
                for bundle in bundles
                for child in bundle.get("children", ())
            ]
            if {child["source_id"] for child in children} != {grant.source_id}:
                raise ValueError("Active grant differs from the published source")
        except (OSError, ValueError, KeyError, TypeError):
            _mark_incompatible(database, runtime, grant, generation)
            continue
        runtime.clear_index_needs_rebuild(grant.document_version_id)
        yield grant, [child for child in children if child.get("retrieval_eligible")]


def active_source_texts(
    database: Database, runtime: RagRuntime, snapshot: GrantSnapshot
) -> Iterator[tuple[ActiveGrant, str]]:
    """Read the exact normalized text for granted, published sources."""
    use_cache = (
        load_index_bundle is _DEFAULT_LOAD_INDEX_BUNDLE
        and callable(getattr(runtime, "get_source_texts", None))
        and callable(getattr(runtime, "store_source_texts", None))
    )
    for grant, generation, directory in _published_corpora(database, runtime, snapshot):
        sources = runtime.get_source_texts(generation) if use_cache else None
        if sources is None:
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
            if use_cache:
                runtime.store_source_texts(generation, sources)
        elif set(sources) != {grant.source_id}:
            raise AppError(503)
        yield grant, sources[grant.source_id]
