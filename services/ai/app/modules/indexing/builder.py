from __future__ import annotations

import re
import shutil
import sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

from rag.citations.source_quotes import unavailable_parts
from rag.indexing.canonical_text import PROJECTION_VERSION, canonical_to_markdown
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.retrieval.corpus import corpus_is_compatible
from sqlalchemy import update
from starlette.concurrency import run_in_threadpool

from app.common.db import Database
from app.common.errors import AppError
from app.common.logging import logger
from app.integrations.document_client import ActiveGrant, DocumentPort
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


def _complete_ingestion_fence(session, fence: tuple[UUID, UUID], index_ref: str) -> None:
    from app.modules.indexing.ingestion_models import IngestionJob, IngestionJobStatus

    completed = session.execute(
        update(IngestionJob)
        .where(
            IngestionJob.id == fence[0],
            IngestionJob.status == IngestionJobStatus.PROCESSING,
            IngestionJob.run_id == fence[1],
        )
        .values(
            status=IngestionJobStatus.SUCCEEDED,
            run_id=None,
            heartbeat_at=datetime.now(UTC),
            index_ref=index_ref,
            error_code=None,
            updated_at=datetime.now(UTC),
        )
    )
    if completed.rowcount != 1:
        raise AppError(409)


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
    configured = runtime.settings.ai_index_root is not None and runtime.has_embedding_config()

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
    ingestion_fence: tuple[UUID, UUID] | None = None,
    cache_retriever: bool = True,
    load_reranker: bool = True,
    record_failure: bool = True,
) -> str:
    """Fetch Canonical artifact, build versioned embedding corpus, and publish READY pointer."""
    runtime.evict_canonical_records(document_version_id)
    root = runtime.settings.ai_index_root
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
        include_held = bool(getattr(runtime.settings, "ai_ingestion_relax_quality_gate", False))
        full_text, _ = await run_in_threadpool(
            lambda: canonical_to_markdown(artifact, include_held=include_held)
        )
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
        with database.SessionLocal.begin() as session:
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
                if ingestion_fence is not None:
                    if existing.corpus_generation_id is None:
                        raise AppError(409)
                    _complete_ingestion_fence(
                        session, ingestion_fence, str(existing.corpus_generation_id)
                    )
                runtime.clear_index_needs_rebuild(document_version_id)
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
            batch_size = getattr(runtime.settings, "ai_embedding_batch_size", 4)
            enc_max = (getattr(encoder, "identity", None) or {}).get("max_input_tokens")
            chunk_max_tokens = (
                min(384, enc_max)
                if isinstance(enc_max, int) and not isinstance(enc_max, bool) and enc_max >= 8
                else 384
            )
            build_corpus(
                [TextDocument(source_id=source_id, text=full_text, format="markdown")],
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
                if ingestion_fence is not None:
                    _complete_ingestion_fence(session, ingestion_fence, str(generation_id))
        except AppError as exc:
            print(f"BUILDER_APP_ERR status={exc.status_code} type={type(exc).__name__} msg={str(exc)[:250]}", file=sys.stderr, flush=True)
            shutil.rmtree(target_dir, ignore_errors=True)
            if record_failure:
                with database.SessionLocal.begin() as session:
                    record_failed_build(
                        session, document_version_id, source_sha256, document_id=document_id
                    )
            raise
        except ValueError as exc:
            print(f"BUILDER_VAL_ERR msg={str(exc)[:250]}", file=sys.stderr, flush=True)
            shutil.rmtree(target_dir, ignore_errors=True)
            if record_failure:
                with database.SessionLocal.begin() as session:
                    record_failed_build(
                        session, document_version_id, source_sha256, document_id=document_id
                    )
            raise _DeterministicBuildError() from None
        except (OSError, RuntimeError) as exc:
            print(f"BUILDER_RT_ERR type={type(exc).__name__} msg={str(exc)[:250]}", file=sys.stderr, flush=True)
            shutil.rmtree(target_dir, ignore_errors=True)
            if record_failure:
                with database.SessionLocal.begin() as session:
                    record_failed_build(
                        session, document_version_id, source_sha256, document_id=document_id
                    )
            raise AppError(503) from None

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
    return await executor.run(run_build)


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
        if exc.status_code == 404:
            await run_in_threadpool(
                finish_unbuildable,
                database,
                version_id,
                lease_box[0],
                "INDEX_SOURCE_UNAVAILABLE",
                requested_at,
            )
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
