from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from rag.chunking.chunking import CHUNKING_VERSION
from rag.indexing.rag_corpus import CORPUS_VERSION
from rag.retrieval.corpus import corpus_is_compatible
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from app.common.db import Database
from app.common.errors import AppError
from app.config import Settings
from app.integrations.document_client import DocumentPort
from app.modules.indexing.models import IndexedDocumentVersion, IndexStatus
from app.modules.indexing.recovery_models import IndexRecoveryJob, IndexRecoveryStatus
from app.modules.indexing.service import published_directory
from app.runtime.rag_runtime import RagRuntime


@dataclass(frozen=True)
class _RecoveryClaim:
    job_id: UUID
    run_id: UUID
    recovery_key: UUID
    document_id: UUID
    version_id: UUID
    expected_index_ref: str
    target_compatibility_id: str
    document_job_id: UUID | None
    attempts: int


def compatibility_identity(settings: Settings) -> str:
    values = {
        "chunking": CHUNKING_VERSION,
        "corpus": CORPUS_VERSION,
        "encoder_repo": settings.ai_embedding_repo,
        "encoder_revision": settings.ai_embedding_revision,
        "encoder_variant": settings.ai_embedding_variant,
        "encoder_path": (
            str(settings.ai_embedding_model_path)
            if settings.ai_embedding_model_path
            else None
        ),
        "tokenizer_path": (
            str(settings.ai_embedding_tokenizer_path)
            if settings.ai_embedding_tokenizer_path
            else None
        ),
        "max_tokens": settings.ai_embedding_max_tokens,
    }
    serialized = json.dumps(values, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def enqueue_index_recovery(
    database: Database,
    runtime: RagRuntime,
    *,
    document_id: UUID,
    version_id: UUID,
    expected_index_ref: str | None,
    target_compatibility_id: str,
) -> UUID | None:
    if (
        runtime.settings.document_mode != "http"
        or runtime.settings.ai_index_root is None
        or not runtime.has_embedding_config()
        or not expected_index_ref
    ):
        return None
    recovery_key = uuid5(
        NAMESPACE_URL,
        f"lumi-index-recovery:{version_id}:{expected_index_ref}:{target_compatibility_id}",
    )
    now = datetime.now(UTC)
    try:
        with database.SessionLocal.begin() as session:
            active = session.scalar(
                select(IndexRecoveryJob)
                .where(
                    IndexRecoveryJob.document_version_id == version_id,
                    IndexRecoveryJob.status.in_(
                        (
                            IndexRecoveryStatus.ACCEPTED,
                            IndexRecoveryStatus.PROCESSING,
                            IndexRecoveryStatus.WAITING_DOCUMENT,
                        )
                    ),
                )
                .with_for_update()
            )
            if active is not None:
                return active.id
            existing = session.scalar(
                select(IndexRecoveryJob).where(IndexRecoveryJob.recovery_key == recovery_key)
            )
            if existing is not None and existing.status != IndexRecoveryStatus.SUCCEEDED:
                return existing.id
            if existing is not None:
                # A later corruption after a verified rebuild is a new execution,
                # while concurrent requests are still deduped by the active-version index.
                recovery_key = uuid4()
            row = IndexRecoveryJob(
                recovery_key=recovery_key,
                document_id=document_id,
                document_version_id=version_id,
                expected_index_ref=expected_index_ref,
                target_compatibility_id=target_compatibility_id,
                status=IndexRecoveryStatus.ACCEPTED,
                next_action_at=now,
            )
            session.add(row)
            session.flush()
            return row.id
    except IntegrityError:
        with database.SessionLocal() as session:
            existing = session.scalar(
                select(IndexRecoveryJob).where(
                    IndexRecoveryJob.document_version_id == version_id,
                    IndexRecoveryJob.status.in_(
                        (
                            IndexRecoveryStatus.ACCEPTED,
                            IndexRecoveryStatus.PROCESSING,
                            IndexRecoveryStatus.WAITING_DOCUMENT,
                        )
                    ),
                )
            )
            return existing.id if existing is not None else None


def recover_stale_index_recovery_jobs(database: Database, stale_after_seconds: int) -> int:
    now = datetime.now(UTC)
    cutoff = now - timedelta(seconds=stale_after_seconds)
    with database.SessionLocal.begin() as session:
        recovered = session.scalars(
            update(IndexRecoveryJob)
            .where(
                IndexRecoveryJob.status == IndexRecoveryStatus.PROCESSING,
                IndexRecoveryJob.lease_until <= cutoff,
            )
            .values(
                status=IndexRecoveryStatus.ACCEPTED,
                run_id=None,
                lease_until=None,
                next_action_at=now,
            )
            .returning(IndexRecoveryJob.id)
        ).all()
    return len(recovered)


def _claim_next(database: Database, now: datetime, lease_seconds: int) -> _RecoveryClaim | None:
    with database.SessionLocal.begin() as session:
        row = session.scalar(
            select(IndexRecoveryJob)
            .where(
                IndexRecoveryJob.status.in_(
                    (IndexRecoveryStatus.ACCEPTED, IndexRecoveryStatus.WAITING_DOCUMENT)
                ),
                IndexRecoveryJob.next_action_at <= now,
            )
            .order_by(IndexRecoveryJob.next_action_at, IndexRecoveryJob.created_at, IndexRecoveryJob.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if row is None:
            return None
        run_id = uuid4()
        row.status = IndexRecoveryStatus.PROCESSING
        row.run_id = run_id
        row.lease_until = now + timedelta(seconds=lease_seconds)
        row.attempts += 1
        return _RecoveryClaim(
            job_id=row.id,
            run_id=run_id,
            recovery_key=row.recovery_key,
            document_id=row.document_id,
            version_id=row.document_version_id,
            expected_index_ref=row.expected_index_ref,
            target_compatibility_id=row.target_compatibility_id,
            document_job_id=row.document_job_id,
            attempts=row.attempts,
        )


def _finish(
    database: Database,
    claim: _RecoveryClaim,
    *,
    status: IndexRecoveryStatus,
    error_code: str | None = None,
    document_job_id: UUID | None = None,
    result_index_ref: str | None = None,
    next_action_at: datetime | None = None,
) -> bool:
    now = datetime.now(UTC)
    with database.SessionLocal.begin() as session:
        row = session.scalar(
            select(IndexRecoveryJob)
            .where(IndexRecoveryJob.id == claim.job_id)
            .with_for_update()
        )
        if (
            row is None
            or row.status != IndexRecoveryStatus.PROCESSING
            or row.run_id != claim.run_id
        ):
            return False
        row.status = status
        row.run_id = None
        row.lease_until = None
        row.document_job_id = document_job_id if document_job_id is not None else row.document_job_id
        row.error_code = error_code
        row.result_index_ref = result_index_ref
        row.next_action_at = next_action_at or now
        row.updated_at = now
        return True


def _retry_at(claim: _RecoveryClaim, settings: Settings) -> datetime:
    exponent_cap = (
        settings.ai_ingestion_backoff_max_seconds // settings.ai_ingestion_backoff_min_seconds
    ).bit_length()
    exponent = min(max(claim.attempts - 1, 0), exponent_cap)
    seconds = min(
        settings.ai_ingestion_backoff_max_seconds,
        settings.ai_ingestion_backoff_min_seconds * 2**exponent,
    )
    return datetime.now(UTC) + timedelta(seconds=seconds)


def _local_index_is_usable(database: Database, runtime: RagRuntime, version_id: UUID, index_ref: str) -> bool:
    if not index_ref:
        return False
    try:
        generation_id = UUID(index_ref)
    except ValueError:
        return False
    with database.SessionLocal() as session:
        row = session.get(IndexedDocumentVersion, version_id)
        if (
            row is None
            or row.status != IndexStatus.READY
            or row.corpus_generation_id != generation_id
            or row.artifact_path is None
        ):
            return False
        directory = published_directory(
            runtime.settings.ai_index_root, generation_id, row.artifact_path
        ) if runtime.settings.ai_index_root is not None else None
    if directory is None:
        return False
    encoder = runtime.try_encoder()
    if encoder is None:
        raise AppError(503)
    return corpus_is_compatible(directory, encoder=encoder)


async def process_next_index_recovery_job(
    database: Database,
    runtime: RagRuntime,
    document: DocumentPort,
    correlation_id: str,
) -> dict[str, int]:
    if runtime.settings.document_mode != "http":
        return {"index_recovery_completed": 0, "index_recovery_failed": 0, "index_recovery_retried": 0}
    claim = await run_in_threadpool(
        _claim_next,
        database,
        datetime.now(UTC),
        runtime.settings.ai_stale_operation_seconds,
    )
    if claim is None:
        return {"index_recovery_completed": 0, "index_recovery_failed": 0, "index_recovery_retried": 0}
    counts = {"index_recovery_completed": 0, "index_recovery_failed": 0, "index_recovery_retried": 0}
    try:
        if runtime.settings.ai_testing_recovery_delay_seconds:
            await asyncio.sleep(runtime.settings.ai_testing_recovery_delay_seconds)
        if claim.document_job_id is None:
            result = await document.request_index_rebuild(
                claim.document_id,
                claim.version_id,
                claim.recovery_key,
                claim.expected_index_ref,
                correlation_id,
            )
        else:
            result = await document.get_index_rebuild(
                claim.document_id,
                claim.version_id,
                claim.document_job_id,
                claim.recovery_key,
                claim.expected_index_ref,
                correlation_id,
            )
        if not result.active_version or not result.authorized:
            if await run_in_threadpool(
                _finish,
                database,
                claim,
                status=IndexRecoveryStatus.FAILED,
                error_code="DOCUMENT_SOURCE_REVOKED_OR_SUPERSEDED",
                document_job_id=result.job_id,
            ):
                counts["index_recovery_failed"] = 1
            return counts
        if result.status in {"PENDING", "PROCESSING"}:
            if await run_in_threadpool(
                _finish,
                database,
                claim,
                status=IndexRecoveryStatus.WAITING_DOCUMENT,
                document_job_id=result.job_id,
                next_action_at=_retry_at(claim, runtime.settings),
            ):
                counts["index_recovery_retried"] = 1
            return counts
        if result.status == "FAILED":
            if await run_in_threadpool(
                _finish,
                database,
                claim,
                status=IndexRecoveryStatus.FAILED,
                error_code=result.error_code or "DOCUMENT_REINDEX_FAILED",
                document_job_id=result.job_id,
            ):
                counts["index_recovery_failed"] = 1
            return counts
        if result.status == "SUCCEEDED":
            usable = await run_in_threadpool(
                _local_index_is_usable,
                database,
                runtime,
                claim.version_id,
                result.index_ref or "",
            )
            if not usable:
                if await run_in_threadpool(
                    _finish,
                    database,
                    claim,
                    status=IndexRecoveryStatus.FAILED,
                    error_code="REBUILT_INDEX_NOT_USABLE",
                    document_job_id=result.job_id,
                ):
                    counts["index_recovery_failed"] = 1
                return counts
            if await run_in_threadpool(
                _finish,
                database,
                claim,
                status=IndexRecoveryStatus.SUCCEEDED,
                document_job_id=result.job_id,
                result_index_ref=result.index_ref,
            ):
                counts["index_recovery_completed"] = 1
            return counts
        raise AppError(503)
    except AppError as error:
        if error.status_code in {409, 429, 503}:
            if await run_in_threadpool(
                _finish,
                database,
                claim,
                status=IndexRecoveryStatus.ACCEPTED,
                next_action_at=_retry_at(claim, runtime.settings),
            ):
                counts["index_recovery_retried"] = 1
        else:
            if await run_in_threadpool(
                _finish,
                database,
                claim,
                status=IndexRecoveryStatus.FAILED,
                error_code="DOCUMENT_REINDEX_REJECTED",
            ):
                counts["index_recovery_failed"] = 1
    except (KeyError, TypeError, ValueError, RuntimeError):
        if await run_in_threadpool(
            _finish,
            database,
            claim,
            status=IndexRecoveryStatus.FAILED,
            error_code="INDEX_RECOVERY_FAILED",
        ):
            counts["index_recovery_failed"] = 1
    return counts
