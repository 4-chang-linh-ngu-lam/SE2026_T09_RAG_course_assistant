from __future__ import annotations

import re
import shutil
import time
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

from rag.chunking.chunking import CHUNKING_VERSION
from rag.citations.source_quotes import unavailable_parts
from rag.embedding.contracts import compatible_encoder_identity
from rag.indexing.canonical_text import PROJECTION_VERSION, canonical_to_markdown
from rag.indexing.persistent import PersistentCorpusIndexer
from rag.indexing.store_errors import QdrantStoreError
from rag.storage.s3 import StorageError
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.retrieval.corpus import corpus_is_compatible
from rag.worker.spans import trace_span
from starlette.concurrency import run_in_threadpool

from app.common.db import Database
from app.common.errors import AppError
from app.common.logging import logger
from app.integrations.document_client import ActiveGrant, DocumentPort
from app.modules.indexing.generations import (
    IndexingAttemptConflict,
    IndexingRunRepository,
)
from app.modules.indexing.models import IndexedDocumentVersion, IndexStatus
from app.modules.indexing.service import (
    claim_rebuild,
    complete_build,
    finish_unbuildable,
    publish_generation,
    published_directory,
    record_build_attempt_failure,
    record_failed_build,
    record_rebuild_needed,
    renew_build_lease,
    request_build,
)
from app.runtime.executor import operation_heartbeat
from app.runtime.rag_runtime import RagRuntime, trim_process_memory

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class _DeterministicBuildError(AppError):
    """Non-retriable canonical/chunking defect (avoid infinite worker retries)."""

    def __init__(self) -> None:
        super().__init__(503)


def _mark_unconfigured(
    database: Database,
    runtime: RagRuntime,
    document_id: UUID,
    document_version_id: UUID,
    canonical_sha256: str | None,
) -> None:
    placeholder = (
        canonical_sha256
        if isinstance(canonical_sha256, str) and _SHA256_RE.fullmatch(canonical_sha256)
        else ("0" * 64)
    )
    with database.SessionLocal.begin() as session:
        record_rebuild_needed(
            session,
            document_version_id,
            placeholder,
            document_id=document_id,
            error_code="INDEX_UNCONFIGURED",
            overwrite_ready=False,
        )
    runtime.mark_index_needs_rebuild(document_version_id, document_id, reason="INDEX_UNCONFIGURED")


def _expand_building_generations(
    database: Database,
    runtime: RagRuntime,
    *,
    resolved_root: Path,
    source_id: str,
    full_text: str,
    canonical_digest: str,
    encoder,
    chunk_max_tokens: int,
    batch_size: int,
    correlation_id: str,
) -> int:
    """Index the version into every BUILDING generation (blue/green expand phase).

    The served pointer is not touched: activation re-points versions once the
    target covers them. A failure here leaves the target incomplete, which the
    activation gate reports; it never fails the build that serves students now.
    """
    store = runtime.corpus_store()
    if store is None:
        return 0
    repo = IndexingRunRepository(database.SessionLocal)
    expanded = 0
    for target in repo.building_generations():
        indexer = PersistentCorpusIndexer(
            store=store,
            repository=repo,
            work_root=resolved_root / ".staging",
            lease_seconds=getattr(runtime.settings, "ai_indexing_lease_seconds", 60),
            qdrant_index=runtime.qdrant_index(),
            corpus_timeout_seconds=getattr(
                runtime.settings, "ai_corpus_isolation_timeout_seconds", None
            ),
            trace_id=correlation_id,
        )
        try:
            result = indexer.index(
                TextDocument(source_id=source_id, text=full_text, format="canonical"),
                generation_id=UUID(target["id"]),
                canonical_sha256=canonical_digest,
                encoder=encoder,
                max_tokens=chunk_max_tokens,
                batch_size=batch_size,
                source_projection=PROJECTION_VERSION,
                embedding_cache_dir=resolved_root / ".embedding_cache",
            )
        except (IndexingAttemptConflict, OSError, RuntimeError, ValueError, StorageError):
            logger.warning("index_expand_failed")
            continue
        directory = result.get("directory")
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)
        expanded += 1
    return expanded


async def request_index_build(
    database: Database,
    runtime: RagRuntime,
    *,
    document_id: UUID,
    document_version_id: UUID,
    canonical_sha256: str | None = None,
) -> str:
    """Queue the build for ai-worker (``POST /index/build`` answers 202 at once).

    Building a textbook takes minutes, longer than the caller waits; a build inside
    the request made Document time out, retry and start a duplicate build.
    """
    runtime.evict_canonical_records(document_version_id)
    use_s3 = getattr(runtime.settings, "ai_storage_mode", "local") == "s3"
    configured_root = (
        runtime.bundle_cache_root() if use_s3 else runtime.settings.ai_index_root
    )
    configured = configured_root is not None and runtime.has_embedding_config()

    def record() -> None:
        with database.SessionLocal.begin() as session:
            request_build(
                session,
                document_version_id,
                document_id=document_id,
                canonical_sha256=canonical_sha256,
                error_code="INDEX_NEEDS_REBUILD" if configured else "INDEX_UNCONFIGURED",
            )

    await run_in_threadpool(record)
    if not configured:
        runtime.mark_index_needs_rebuild(
            document_version_id, document_id, reason="INDEX_UNCONFIGURED"
        )
        return "skipped_unconfigured"
    return "queued"


async def build_and_publish_version(
    database: Database,
    runtime: RagRuntime,
    document: DocumentPort,
    *,
    document_id: UUID,
    document_version_id: UUID,
    correlation_id: str,
    canonical_sha256: str | None = None,
    cache_retriever: bool = True,
    load_reranker: bool = True,
    record_failure: bool = True,
) -> str:
    """Fetch Canonical artifact, build versioned embedding corpus, and publish READY pointer."""
    runtime.evict_canonical_records(document_version_id)
    use_s3 = getattr(runtime.settings, "ai_storage_mode", "local") == "s3"
    root = runtime.bundle_cache_root() if use_s3 else runtime.settings.ai_index_root
    if (
        root is None
        or not runtime.has_embedding_config()
        or not hasattr(document, "canonical_artifact")
    ):
        await run_in_threadpool(
            _mark_unconfigured,
            database,
            runtime,
            document_id,
            document_version_id,
            canonical_sha256,
        )
        return "skipped_unconfigured"

    grant = ActiveGrant(
        document_id=document_id,
        document_version_id=document_version_id,
        source_id=str(document_version_id),
    )
    artifact = await document.canonical_artifact(grant, correlation_id)
    if artifact is None:
        raise AppError(404)
    try:
        full_text, _ = await run_in_threadpool(canonical_to_markdown, artifact)
    except ValueError:
        del artifact
        raise _DeterministicBuildError() from None
    del artifact
    usable = full_text
    for marker in unavailable_parts(full_text):
        usable = usable.replace(marker, "")
    if not usable.strip():
        # Only held/unreadable markers: nothing a student question could be answered from.
        return "skipped_empty"

    def build_and_commit() -> str:
        source_id = str(document_version_id)
        source_sha256 = sha256(full_text.encode("utf-8")).hexdigest()
        encoder = runtime.encoder()
        batch_size = getattr(runtime.settings, "ai_embedding_batch_size", 4)
        enc_max = (getattr(encoder, "identity", None) or {}).get("max_input_tokens")
        chunk_max_tokens = (
            min(384, enc_max)
            if isinstance(enc_max, int) and not isinstance(enc_max, bool) and enc_max >= 8
            else 384
        )
        canonical_digest = (
            canonical_sha256.lower()
            if isinstance(canonical_sha256, str)
            and _SHA256_RE.fullmatch(canonical_sha256.lower())
            else source_sha256
        )

        def _expand_after() -> None:
            try:
                expand_root = Path(root).resolve(strict=True)
            except OSError:
                return
            _expand_building_generations(
                database,
                runtime,
                resolved_root=expand_root,
                source_id=source_id,
                full_text=full_text,
                canonical_digest=canonical_digest,
                encoder=encoder,
                chunk_max_tokens=chunk_max_tokens,
                batch_size=batch_size,
                correlation_id=correlation_id,
            )
        with database.SessionLocal() as session:
            existing = session.get(IndexedDocumentVersion, document_version_id)
            # A corpus from an older chunker or different encoder no longer loads;
            # rebuild it from source instead of reporting it ready.
            if (
                existing is not None
                and existing.status == IndexStatus.READY
                and existing.source_sha256 == source_sha256
                and (
                    directory := published_directory(
                        root, existing.corpus_generation_id, existing.artifact_path
                    )
                )
                is not None
                and corpus_is_compatible(
                    directory, encoder=encoder, projection_version=PROJECTION_VERSION
                )
            ):
                runtime.clear_index_needs_rebuild(document_version_id)
                if use_s3:
                    _expand_after()
                return "already_ready"
            expected_gen_id = (
                existing.corpus_generation_id
                if existing is not None and existing.status == IndexStatus.READY
                else None
            )

        try:
            resolved_root = Path(root).resolve(strict=True)
        except OSError:
            raise AppError(503) from None
        generation_id = uuid4()
        target_dir = resolved_root / str(generation_id)
        try:
            if use_s3:
                store = runtime.corpus_store()
                if store is None:
                    raise AppError(503)
                repo = IndexingRunRepository(database.SessionLocal)
                active_gen = repo.ensure_active_generation(
                    "default",
                    configuration={
                        "embedding": compatible_encoder_identity(encoder.identity),
                        "chunking_version": CHUNKING_VERSION,
                        "projection_version": PROJECTION_VERSION,
                    },
                )
                indexer = PersistentCorpusIndexer(
                    store=store,
                    repository=repo,
                    work_root=resolved_root / ".staging",
                    lease_seconds=getattr(runtime.settings, "ai_indexing_lease_seconds", 60),
                    qdrant_index=runtime.qdrant_index(),
                    corpus_timeout_seconds=getattr(
                        runtime.settings, "ai_corpus_isolation_timeout_seconds", None
                    ),
                    trace_id=correlation_id,
                )
                encoder_factory, encoder_factory_kwargs = (
                    runtime.encoder_factory_spec()
                    if hasattr(runtime, "encoder_factory_spec")
                    else (None, None)
                )
                result = indexer.index(
                    TextDocument(source_id=source_id, text=full_text, format="canonical"),
                    generation_id=UUID(active_gen["id"]),
                    canonical_sha256=canonical_digest,
                    encoder=encoder,
                    max_tokens=chunk_max_tokens,
                    batch_size=batch_size,
                    source_projection=PROJECTION_VERSION,
                    embedding_cache_dir=resolved_root / ".embedding_cache",
                    encoder_factory=encoder_factory,
                    encoder_factory_kwargs=encoder_factory_kwargs,
                )
                run = result["run"]
                if result["status"] == "already_verified":
                    ref = store.reference_from_manifest(
                        run["manifest_key"], run["manifest_sha256"]
                    )
                else:
                    ref = result["artifact"]
                    if result.get("directory") is not None:
                        target_dir = Path(result["directory"])
                hydrated_dir = store.hydrate_to_cache(ref, resolved_root)
                shutil.rmtree(target_dir, ignore_errors=True)
                with database.SessionLocal.begin() as session:
                    loaded_retriever = publish_generation(
                        session,
                        artifact_root=resolved_root,
                        document_version_id=document_version_id,
                        generation_id=generation_id,
                        source_id=source_id,
                        source_sha256=source_sha256,
                        expected_generation_id=expected_gen_id,
                        encoder=encoder,
                        reranker=runtime.try_reranker() if load_reranker else None,
                        storage_backend="s3",
                        artifact_manifest_key=ref.manifest_key,
                        artifact_manifest_sha256=ref.manifest_sha256,
                        indexing_run_id=UUID(run["id"]),
                        validated_directory=hydrated_dir,
                    )
            else:
                build_corpus(
                    [TextDocument(source_id=source_id, text=full_text, format="canonical")],
                    target_dir,
                    encoder=encoder,
                    max_tokens=chunk_max_tokens,
                    batch_size=batch_size,
                    source_projection=PROJECTION_VERSION,
                    embedding_cache_dir=resolved_root / ".embedding_cache",
                )
                with database.SessionLocal.begin() as session:
                    loaded_retriever = publish_generation(
                        session,
                        artifact_root=resolved_root,
                        document_version_id=document_version_id,
                        generation_id=generation_id,
                        source_id=source_id,
                        source_sha256=source_sha256,
                        expected_generation_id=expected_gen_id,
                        encoder=encoder,
                        reranker=runtime.try_reranker() if load_reranker else None,
                    )
        except IndexingAttemptConflict:
            raise AppError(503) from None
        except (QdrantStoreError, StorageError):
            # Store state, not the corpus, is wrong: retry with the attempt budget
            # instead of marking the version permanently INDEX_BUILD_INVALID.
            shutil.rmtree(target_dir, ignore_errors=True)
            if record_failure:
                with database.SessionLocal.begin() as session:
                    record_failed_build(
                        session, document_version_id, source_sha256, document_id=document_id
                    )
            raise AppError(503) from None
        except AppError:
            shutil.rmtree(target_dir, ignore_errors=True)
            if record_failure:
                with database.SessionLocal.begin() as session:
                    record_failed_build(
                        session, document_version_id, source_sha256, document_id=document_id
                    )
            raise
        except ValueError:
            shutil.rmtree(target_dir, ignore_errors=True)
            if record_failure:
                with database.SessionLocal.begin() as session:
                    record_failed_build(
                        session, document_version_id, source_sha256, document_id=document_id
                    )
            raise _DeterministicBuildError() from None
        except (OSError, RuntimeError):
            shutil.rmtree(target_dir, ignore_errors=True)
            if record_failure:
                with database.SessionLocal.begin() as session:
                    record_failed_build(
                        session, document_version_id, source_sha256, document_id=document_id
                    )
            raise AppError(503) from None

        if use_s3:
            _expand_after()
        if expected_gen_id is not None and expected_gen_id != generation_id:
            runtime.evict_retriever(expected_gen_id)
        runtime.clear_index_needs_rebuild(document_version_id)
        if cache_retriever:
            runtime.store_retriever(generation_id, loaded_retriever)
        else:
            del loaded_retriever
        trim_process_memory()
        return "published"

    def run_build() -> str:
        try:
            with runtime.hold_models() if hasattr(runtime, "hold_models") else _noop_ctx():
                return build_and_commit()
        except ValueError:
            raise _DeterministicBuildError() from None

    executor = getattr(runtime, "index_executor", runtime.background_executor)
    started = time.perf_counter()
    with trace_span(
        trace_id=correlation_id,
        stage="index_build",
        document_id=str(document_id),
        version_id=str(document_version_id),
    ):
        outcome = await executor.run(run_build)
    if outcome == "published":
        metrics = getattr(runtime, "metrics", None)
        if metrics is not None and hasattr(metrics, "record_event"):
            metrics.record_event(
                "index_succeeded",
                stage="index_build",
                seconds=time.perf_counter() - started,
            )
    return outcome


def _noop_ctx():
    from contextlib import nullcontext

    return nullcontext()


async def retry_next_index(
    database: Database,
    runtime: RagRuntime,
    document: DocumentPort,
    correlation_id: str,
    *,
    cache_retriever: bool = True,
    load_reranker: bool = True,
) -> None:
    if not runtime.has_embedding_config() or runtime.settings.document_mode != "http":
        return
    lease_seconds = runtime.settings.ai_stale_operation_seconds
    claim = await run_in_threadpool(claim_rebuild, database, lease_seconds)
    if claim is None:
        return
    document_id, version_id, lease, requested_at = claim
    lease_box = [lease]

    def refresh_lease() -> bool:
        renewed = renew_build_lease(database, version_id, lease_box[0], lease_seconds)
        if renewed is None:
            return False
        lease_box[0] = renewed
        return True

    try:
        started = time.perf_counter()
        async with operation_heartbeat(lease_seconds, refresh_lease):
            outcome = await build_and_publish_version(
                database,
                runtime,
                document,
                document_id=document_id,
                document_version_id=version_id,
                correlation_id=correlation_id,
                cache_retriever=cache_retriever,
                load_reranker=load_reranker,
                record_failure=False,
            )
    except AppError as exc:
        elapsed = time.perf_counter() - started
        metrics = getattr(runtime, "metrics", None)
        if exc.status_code == 404:
            await run_in_threadpool(
                finish_unbuildable,
                database,
                version_id,
                lease_box[0],
                "INDEX_SOURCE_UNAVAILABLE",
                requested_at,
            )
            if metrics is not None and hasattr(metrics, "record_event"):
                metrics.record_event("index_failed", stage="index_build", seconds=elapsed)
        else:
            permanent = isinstance(exc, _DeterministicBuildError)
            exhausted = await run_in_threadpool(
                record_build_attempt_failure,
                database,
                version_id,
                lease_box[0],
                requested_at=requested_at,
                max_attempts=getattr(runtime.settings, "ai_index_build_max_attempts", 5),
                permanent=permanent,
                error_code="INDEX_BUILD_INVALID" if permanent else "INDEX_BUILD_FAILED",
            )
            if metrics is not None and hasattr(metrics, "record_event"):
                metrics.record_event(
                    "index_failed" if exhausted else "index_retry_scheduled",
                    stage="index_build",
                    seconds=elapsed,
                )
            if exhausted:
                logger.warning("index_build_exhausted")
    else:
        if outcome == "skipped_empty":
            await run_in_threadpool(
                finish_unbuildable,
                database,
                version_id,
                lease_box[0],
                "INDEX_EMPTY_SOURCE",
                requested_at,
            )
        elif outcome in ("published", "already_ready"):
            await run_in_threadpool(complete_build, database, version_id, lease_box[0], requested_at)
