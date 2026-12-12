from __future__ import annotations

import re
import shutil
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

from rag.indexing.canonical_text import canonical_to_markdown
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.retrieval.corpus import corpus_is_compatible
from starlette.concurrency import run_in_threadpool

from app.common.db import Database
from app.common.errors import AppError
from app.common.logging import logger
from app.integrations.document_client import ActiveGrant, DocumentPort
from app.modules.indexing.models import IndexedDocumentVersion, IndexStatus
from app.modules.indexing.service import (
    claim_rebuild,
    complete_existing_ingestion_job,
    finish_unbuildable,
    publish_generation,
    record_failed_build,
    record_rebuild_needed,
)
from app.runtime.rag_runtime import RagRuntime

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_BUILD_FAILURES = {
    "Embedding response dimensions or values are invalid": "embedding_dimensions_invalid",
    "Embedding response model differs from the configured corpus identity": "embedding_model_mismatch",
    "Embedding response model omitted its provider namespace": "embedding_model_alias_unqualified",
    "Embedding response count mismatch": "embedding_item_count_mismatch",
    "Embedding response indexes are invalid": "embedding_indexes_invalid",
    "Embedding vector has invalid norm": "embedding_vector_norm_invalid",
    "Embedding input exceeds the configured request token limit": "embedding_request_token_limit",
    "OpenRouter requests-per-minute limit is active": "external_budget_rate_limit",
    "OpenRouter concurrent request limit is active": "external_budget_concurrency_limit",
    "Embedding usage unavailable; reservation held": "embedding_usage_unavailable",
    "Embedding provider unavailable; reservation held": "embedding_transport_failed",
}


def _safe_build_failure_code(error: Exception) -> str:
    if isinstance(error, ValueError):
        return _SAFE_BUILD_FAILURES.get(str(error), "corpus_validation_or_embedding_failed")
    return "corpus_io_or_embedding_failed"


_SAFE_BUILD_FAILURE_EVENTS = {
    "embedding_dimensions_invalid": "ingestion_index_corpus_failure_embedding_dimensions",
    "embedding_model_mismatch": "ingestion_index_corpus_failure_embedding_model",
    "embedding_model_alias_unqualified": "ingestion_index_corpus_failure_embedding_model_alias",
    "embedding_item_count_mismatch": "ingestion_index_corpus_failure_embedding_item_count",
    "embedding_indexes_invalid": "ingestion_index_corpus_failure_embedding_indexes",
    "embedding_vector_norm_invalid": "ingestion_index_corpus_failure_embedding_norm",
    "embedding_usage_unavailable": "ingestion_index_corpus_failure_embedding_usage",
    "embedding_transport_failed": "ingestion_index_corpus_failure_embedding_transport",
    "embedding_request_token_limit": "ingestion_index_corpus_failure_validation",
    "external_budget_rate_limit": "ingestion_index_corpus_failure_budget_rate_limit",
    "external_budget_concurrency_limit": "ingestion_index_corpus_failure_budget_rate_limit",
    "corpus_validation_or_embedding_failed": "ingestion_index_corpus_failure_validation",
    "corpus_io_or_embedding_failed": "ingestion_index_corpus_failure_io",
}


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

    def build_and_commit() -> str:
        full_text, _ = canonical_to_markdown(artifact)
        if not full_text.strip():
            return "skipped_empty"
        source_id = str(document_version_id)
        source_sha256 = sha256(full_text.encode("utf-8")).hexdigest()
        try:
            encoder = runtime.encoder()
        except AppError as exc:
            if exc.status_code == 503:
                logger.warning("ingestion_index_embedding_unavailable")
            raise
        with database.SessionLocal() as session:
            existing = session.get(IndexedDocumentVersion, document_version_id)
            # A corpus from an older chunker or different encoder no longer loads;
            # rebuild it from source instead of reporting it ready.
            if (
                existing is not None
                and existing.status == IndexStatus.READY
                and existing.source_sha256 == source_sha256
                and (
                    directory := runtime.published_index_directory(
                        existing.corpus_generation_id, existing.artifact_path
                    )
                )
                is not None
                and corpus_is_compatible(directory, encoder=encoder)
            ):
                runtime.clear_index_needs_rebuild(document_version_id)
                if ingestion_fence is not None:
                    with database.SessionLocal.begin() as session:
                        current = session.get(IndexedDocumentVersion, document_version_id)
                        if (
                            current is None
                            or current.status != IndexStatus.READY
                            or current.corpus_generation_id is None
                        ):
                            raise AppError(409)
                        complete_existing_ingestion_job(
                            session,
                            job_id=ingestion_fence[0],
                            run_id=ingestion_fence[1],
                            index_ref=str(current.corpus_generation_id),
                        )
                return "already_ready"
            expected_gen_id = (
                existing.corpus_generation_id
                if existing is not None and existing.status == IndexStatus.READY
                else None
            )

        try:
            resolved_root = Path(root).resolve(strict=True)
        except OSError:
            logger.warning("ingestion_index_local_root_unavailable")
            raise AppError(503) from None
        generation_id = uuid4()
        target_dir = resolved_root / str(generation_id)
        stage = "corpus_build"
        embedding_completed = False

        def record_embedding_progress(completed: int, total: int) -> None:
            nonlocal embedding_completed
            if type(completed) is int and type(total) is int and completed >= total:
                embedding_completed = True

        logger.info("ingestion_index_corpus_build_started")
        try:
            build_corpus(
                [TextDocument(source_id=source_id, text=full_text, format="markdown")],
                target_dir,
                encoder=encoder,
                batch_size=128,
                progress=record_embedding_progress,
            )
            logger.info("ingestion_index_corpus_build_completed")
            stage = "artifact_publish"
            published_artifact_path = runtime.publish_index_generation(
                generation_id, target_dir
            )
            logger.info("ingestion_index_artifact_published")
            stage = "generation_publish"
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
                    published_artifact_path=published_artifact_path,
                    reranker=runtime.reranker(),
                    ingestion_fence=ingestion_fence,
                )
            logger.info("ingestion_index_generation_published")
        except AppError:
            stage_event = {
                "artifact_publish": "ingestion_index_artifact_publish_unavailable",
                "generation_publish": "ingestion_index_generation_publish_unavailable",
            }.get(stage, "ingestion_index_dependency_retry")
            logger.warning(stage_event)
            shutil.rmtree(target_dir, ignore_errors=True)
            with database.SessionLocal.begin() as session:
                record_failed_build(session, document_version_id, source_sha256)
            raise
        except (OSError, ValueError, RuntimeError) as exc:
            logger.warning(_SAFE_BUILD_FAILURE_EVENTS[_safe_build_failure_code(exc)])
            stage_event = {
                "artifact_publish": "ingestion_index_artifact_publish_failed",
                "generation_publish": "ingestion_index_generation_publish_failed",
                "corpus_build": (
                    "ingestion_index_corpus_post_embedding_failed"
                    if embedding_completed
                    else "ingestion_index_corpus_pre_embedding_failed"
                ),
            }.get(stage, "ingestion_index_corpus_build_failed")
            logger.warning(stage_event)
            shutil.rmtree(target_dir, ignore_errors=True)
            with database.SessionLocal.begin() as session:
                record_failed_build(session, document_version_id, source_sha256)
            raise AppError(503) from None

        if expected_gen_id is not None and expected_gen_id != generation_id:
            runtime.evict_retriever(expected_gen_id)
        runtime.clear_index_needs_rebuild(document_version_id)
        runtime.store_retriever(generation_id, loaded_retriever)
        runtime.cleanup_local_index_build(target_dir)
        return "published"

    return await runtime.background_executor.run(build_and_commit)


async def retry_next_index(
    database: Database, runtime: RagRuntime, document: DocumentPort, correlation_id: str
) -> None:
    if not runtime.has_embedding_config() or runtime.settings.document_mode != "http":
        return
    claim = await run_in_threadpool(
        claim_rebuild, database, runtime.settings.ai_stale_operation_seconds
    )
    if claim is None:
        return
    document_id, version_id, lease = claim
    try:
        outcome = await build_and_publish_version(
            database,
            runtime,
            document,
            document_id=document_id,
            document_version_id=version_id,
            correlation_id=correlation_id,
        )
    except AppError as exc:
        if exc.status_code == 404:
            await run_in_threadpool(
                finish_unbuildable, database, version_id, lease, "INDEX_SOURCE_UNAVAILABLE"
            )
        else:
            raise
    else:
        if outcome == "skipped_empty":
            await run_in_threadpool(
                finish_unbuildable, database, version_id, lease, "INDEX_EMPTY_SOURCE"
            )
