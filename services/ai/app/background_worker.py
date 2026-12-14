import argparse
import asyncio
import json
import logging.config
import math
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
from rag.worker.spans import trace_span
from sqlalchemy import func, select, update
from starlette.concurrency import run_in_threadpool

from app.common.db import Database
from app.common.errors import AppError
from app.common.logging import error_fields, logger, server_log_config
from app.config import Settings
from app.integrations.core_client import CoreClient, CurrentUser
from app.integrations.document_client import (
    DocumentPort,
    HttpDocumentClient,
    LocalDevDocumentClient,
)
from app.integrations.learning_client import HttpLearningClient, LearningPort
from app.modules.indexing.builder import retry_next_index
from app.modules.indexing.generations import IndexingRunRepository
from app.modules.indexing.reconcile import AiArtifactReconciler
from app.modules.indexing.service import (
    collect_unreferenced_generations,
    purge_deleted_run_artifacts,
)
from app.modules.quiz.models import JobStatus, QuizJob
from app.modules.quiz.service import retry_pending_exports, run_queued_job
from app.modules.tutor.compaction import compact_conversation_with_scope
from app.modules.tutor.models import Conversation, Message, MessageRole, MessageStatus
from app.runtime.rag_runtime import RagRuntime


def recover_stale_state(
    database: Database,
    stale_after_seconds: int = 300,
    *,
    max_job_recoveries: int = 2,
) -> dict[str, int]:
    """Fail orphaned streaming tutor replies and requeue stalled running quiz jobs."""
    now = datetime.now(UTC)
    cutoff = now - timedelta(seconds=stale_after_seconds)
    cap = max(1, int(max_job_recoveries))
    with database.SessionLocal.begin() as session:
        message_ids = list(
            session.scalars(
                update(Message)
                .where(
                    Message.role == MessageRole.ASSISTANT,
                    Message.status == MessageStatus.STREAMING,
                    func.coalesce(Message.heartbeat_at, Message.created_at) <= cutoff,
                )
                .values(
                    status=MessageStatus.FAILED,
                    content=None,
                    rendered_payload_json=None,
                    pedagogical_hint=None,
                )
                .returning(Message.id)
            ).all()
        )
        exhausted_ids = list(
            session.scalars(
                update(QuizJob)
                .where(
                    QuizJob.status == JobStatus.RUNNING,
                    QuizJob.updated_at <= cutoff,
                    QuizJob.transient_retries >= cap,
                )
                .values(
                    status=JobStatus.FAILED,
                    run_id=None,
                    error_code="JOB_RECOVERY_EXHAUSTED",
                    updated_at=now,
                )
                .returning(QuizJob.id)
            ).all()
        )
        job_ids = list(
            session.scalars(
                update(QuizJob)
                .where(
                    QuizJob.status == JobStatus.RUNNING,
                    QuizJob.updated_at <= cutoff,
                    QuizJob.transient_retries < cap,
                )
                .values(
                    status=JobStatus.QUEUED,
                    run_id=None,
                    error_code=None,
                    transient_retries=QuizJob.transient_retries + 1,
                    updated_at=now,
                )
                .returning(QuizJob.id)
            ).all()
        )
    if message_ids or job_ids:
        logger.info("stale_state_recovered")
    if job_ids:
        logger.info("quiz_job_recovered")
    if exhausted_ids:
        logger.warning("quiz_job_recovery_exhausted")
    return {"stale_messages": len(message_ids), "recovered_jobs": len(job_ids)}


async def run_quiz_step(
    database: Database,
    runtime: RagRuntime,
    core: CoreClient,
    document: DocumentPort,
    learning: LearningPort,
    correlation_id: str,
) -> tuple[int, int]:
    def next_queued_job() -> QuizJob | None:
        with database.SessionLocal() as session:
            return session.scalar(
                select(QuizJob)
                .where(QuizJob.status == JobStatus.QUEUED)
                .order_by(QuizJob.updated_at, QuizJob.id)
                .limit(1)
            )

    jobs_completed = 0
    jobs_failed = 0
    job = await run_in_threadpool(next_queued_job)
    if job is not None:
        teacher = CurrentUser(
            id=job.requested_by,
            school_id=job.school_id,
            roles=("LECTURER",),
            status="ACTIVE",
        )
        try:
            await run_queued_job(
                runtime,
                database,
                core,
                document,
                teacher,
                job.class_id,
                job.id,
                correlation_id,
                learning=learning,
            )
            jobs_completed += 1
        except AppError as exc:
            if exc.status_code != 409:
                jobs_failed += 1
                logger.error("worker_cycle_failed", extra=error_fields(exc))
        except Exception as exc:  # noqa: BLE001 - one job's defect must not stop the worker.
            # run_queued_job already marked the job failed; any defect in one job
            # (KeyError, AttributeError, a model-library error...) must not stop
            # exports, indexing and the next jobs. CancelledError still propagates.
            jobs_failed += 1
            logger.error("worker_cycle_failed", extra=error_fields(exc))
    return jobs_completed, jobs_failed


async def run_export_step(
    database: Database,
    core: CoreClient,
    document: DocumentPort,
    learning: LearningPort,
    correlation_id: str,
    *,
    export_limit: int = 20,
) -> dict[str, int]:
    export_counts = await retry_pending_exports(
        database, core, document, learning, correlation_id, limit=export_limit
    )
    if export_counts["exports_sent"] or export_counts["exports_blocked"]:
        logger.info("quiz_export_retried")
    return export_counts


async def run_index_step(
    database: Database,
    runtime: RagRuntime,
    document: DocumentPort,
    correlation_id: str,
) -> None:
    metrics = getattr(runtime, "metrics", None)
    with trace_span(trace_id=correlation_id, stage="index_step"):
        if hasattr(database, "SessionLocal") and runtime is not None:
            def _reclaim_and_purge() -> tuple[int, int]:
                repo = IndexingRunRepository(database.SessionLocal)
                reclaimed = len(repo.requeue_expired_indexing())
                purged = purge_deleted_run_artifacts(database, runtime)["runs_purged"]
                return reclaimed, purged

            reclaimed_count, purged_count = await run_in_threadpool(_reclaim_and_purge)
            if reclaimed_count and metrics is not None and hasattr(metrics, "record_event"):
                metrics.record_event("lease_reclaimed", count=reclaimed_count)
            if purged_count:
                logger.info("deleted_run_artifacts_purged")
        await retry_next_index(
            database,
            runtime,
            document,
            correlation_id,
            cache_retriever=False,
            load_reranker=False,
        )
        if await run_index_gc(database, runtime):
            logger.info("index_generations_collected")


async def run_compaction_step(
    database: Database,
    runtime: RagRuntime,
    document: DocumentPort,
    correlation_id: str,
    *,
    limit: int = 3,
) -> int:
    """Compact dirty conversation memories asynchronously under current Document grants."""
    if runtime is None or document is None or not hasattr(database, "SessionLocal"):
        return 0
    if not bool(getattr(runtime.settings, "ai_compaction_enabled", True)):
        return 0

    def _find_dirty() -> list[tuple[UUID, UUID, UUID]]:
        with database.SessionLocal() as session:
            is_postgres = (
                session.bind is not None and session.bind.dialect.name == "postgresql"
            )
            if is_postgres:
                rows = session.scalars(
                    select(Conversation)
                    .where(Conversation.memory_state_json["dirty"].astext == "true")
                    .order_by(Conversation.updated_at.desc())
                    .limit(limit)
                ).all()
                return [(row.id, row.class_id, row.school_id) for row in rows]
            rows = session.scalars(
                select(Conversation)
                .where(Conversation.memory_state_json.isnot(None))
                .order_by(Conversation.updated_at.desc())
                .limit(200)
            ).all()
            dirty: list[tuple[UUID, UUID, UUID]] = []
            for row in rows:
                mem = row.memory_state_json
                if isinstance(mem, dict) and mem.get("dirty") is True:
                    dirty.append((row.id, row.class_id, row.school_id))
                if len(dirty) >= limit:
                    break
            return dirty

    targets = await run_in_threadpool(_find_dirty)
    loop = asyncio.get_running_loop()
    compacted = 0
    for conv_id, class_id, school_id in targets:
        try:
            snapshot = await document.active_grants(class_id, school_id, correlation_id)
        except (AppError, httpx.HTTPError) as exc:
            logger.warning("conversation_compaction_grants_skipped", extra=error_fields(exc))
            continue

        def _recheck_grants(
            _class_id: UUID = class_id,
            _school_id: UUID = school_id,
        ) -> frozenset[str] | None:
            try:
                latest = asyncio.run_coroutine_threadsafe(
                    document.active_grants(_class_id, _school_id, correlation_id),
                    loop,
                ).result(timeout=10.0)
                return latest.source_ids
            except Exception as exc:  # noqa: BLE001 - fail closed if grant recheck fails
                logger.warning(
                    "conversation_compaction_grant_recheck_failed",
                    extra=error_fields(exc),
                )
                return None

        try:
            updated = await run_in_threadpool(
                compact_conversation_with_scope,
                database,
                runtime,
                conv_id,
                snapshot.source_ids,
                recheck_allowed_source_ids=_recheck_grants,
            )
        except Exception as exc:  # noqa: BLE001 - isolate per-conversation worker errors.
            logger.error("conversation_compaction_failed", extra=error_fields(exc))
            continue
        if updated:
            compacted += 1
    return compacted


async def run_worker_cycle(
    database: Database,
    runtime: RagRuntime,
    core: CoreClient,
    document: DocumentPort,
    learning: LearningPort,
    correlation_id: str,
    *,
    stale_after_seconds: int = 300,
    export_limit: int = 20,
    max_job_recoveries: int = 2,
) -> dict[str, int]:
    recovered = await run_in_threadpool(
        recover_stale_state,
        database,
        stale_after_seconds,
        max_job_recoveries=max_job_recoveries,
    )
    jobs_completed, jobs_failed = await run_quiz_step(
        database, runtime, core, document, learning, correlation_id
    )
    export_counts = await run_export_step(
        database, core, document, learning, correlation_id, export_limit=export_limit
    )
    await run_index_step(database, runtime, document, correlation_id)
    if await run_compaction_step(database, runtime, document, correlation_id):
        logger.info("conversations_compacted")
    return {
        **recovered,
        "jobs_completed": jobs_completed,
        "jobs_failed": jobs_failed,
        **export_counts,
    }


_GC_STATE_FILENAME = ".gc_seen.json"
_GC_ORPHAN_STATE_FILENAME = ".gc_orphans_seen.json"


def _load_gc_orphans(root: Path, seen: dict[str, float]) -> None:
    try:
        resolved = Path(root).resolve(strict=True)
        raw = json.loads((resolved / _GC_ORPHAN_STATE_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return
    if not isinstance(raw, dict):
        return
    for key, val in raw.items():
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val):
            seen.setdefault(str(key), float(val))


def _save_gc_orphans(root: Path, seen: dict[str, float]) -> None:
    try:
        resolved = Path(root).resolve(strict=True)
        if not resolved.is_dir():
            return
        state_path = resolved / _GC_ORPHAN_STATE_FILENAME
        if not seen:
            if state_path.exists():
                state_path.unlink()
            return
        payload = json.dumps(
            {str(k): float(v) for k, v in seen.items()},
            ensure_ascii=False,
            sort_keys=True,
        )
        tmp_path = resolved / f".gc_orphans_seen.{uuid4().hex}.tmp"
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, state_path)
    except OSError:
        return


def _load_gc_seen(root: Path, seen: dict[UUID, float]) -> None:
    try:
        resolved = Path(root).resolve(strict=True)
        state_path = resolved / _GC_STATE_FILENAME
        raw = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return
    if not isinstance(raw, dict):
        return
    for key, val in raw.items():
        try:
            gen_id = UUID(str(key))
        except ValueError:
            continue
        if (
            isinstance(val, (int, float))
            and not isinstance(val, bool)
            and math.isfinite(val)
        ):
            seen.setdefault(gen_id, float(val))


def _save_gc_seen(root: Path, seen: dict[UUID, float]) -> None:
    try:
        resolved = Path(root).resolve(strict=True)
        if not resolved.is_dir():
            return
        state_path = resolved / _GC_STATE_FILENAME
        if not seen:
            if state_path.exists():
                state_path.unlink()
            return
        payload = json.dumps(
            {str(gen_id): ts for gen_id, ts in seen.items()},
            ensure_ascii=False,
            sort_keys=True,
        )
        tmp_path = resolved / f".gc_seen.{uuid4().hex}.tmp"
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, state_path)
    except OSError:
        return


def _run_gc_pass(
    database: Database,
    root: Path,
    seen: dict[UUID, float],
    *,
    grace_seconds: float,
    now: float,
    runtime: RagRuntime | None = None,
) -> int:
    _load_gc_seen(root, seen)
    removed = collect_unreferenced_generations(
        database,
        root,
        seen,
        grace_seconds=grace_seconds,
        now=now,
    )
    _save_gc_seen(root, seen)

    if runtime is not None:
        settings = runtime.settings
        has_s3 = getattr(settings, "ai_storage_mode", "local") == "s3"
        has_qdrant = bool(getattr(settings, "ai_qdrant_url", None))
        if has_s3 or has_qdrant:
            store = runtime.corpus_store() if has_s3 else None
            storage = store.storage if store is not None else None
            qdrant_index = runtime.qdrant_index() if has_qdrant else None
            orphan_seen = getattr(runtime, "index_gc_orphan_seen", None)
            if orphan_seen is None:
                orphan_seen = {}
            _load_gc_orphans(root, orphan_seen)
            can_apply = storage is None or (
                not storage.read_only and {"list", "delete"}.issubset(storage.capabilities)
            )
            reconciler = AiArtifactReconciler(
                database,
                storage=storage,
                qdrant_index=qdrant_index,
                grace_seconds=grace_seconds,
                now_fn=lambda: now,
            )
            result = reconciler.reconcile(
                dry_run=not can_apply, seen_orphans=orphan_seen
            )
            _save_gc_orphans(root, orphan_seen)
            data_plane_removed = len(result["deleted_s3_keys"]) + len(
                result["deleted_qdrant_collections"]
            )
            removed += data_plane_removed
            metrics = getattr(runtime, "metrics", None)
            if metrics is not None:
                if hasattr(metrics, "set_gauge"):
                    metrics.set_gauge("missing_artifacts", len(result["missing_artifacts"]))
                    metrics.set_gauge(
                        "orphan_artifacts",
                        len(result["orphan_s3_keys"]) + len(result["orphan_qdrant_collections"]),
                    )
                if data_plane_removed and hasattr(metrics, "record_event"):
                    metrics.record_event("gc_removed", stage="index_gc", count=data_plane_removed)
    return removed


async def run_index_gc(database: Database, runtime: RagRuntime, *, now: float | None = None) -> int:
    """Remove unreferenced corpus generations at most once per GC interval."""
    if runtime is None:
        return 0
    settings = runtime.settings
    root = getattr(settings, "ai_index_root", None)
    if root is None or not hasattr(database, "SessionLocal"):
        return 0
    now = time.time() if now is None else now
    last = getattr(runtime, "index_gc_last_run", None)
    if last is not None and now - last < settings.ai_index_gc_interval_seconds:
        return 0
    runtime.index_gc_last_run = now
    return await run_in_threadpool(
        _run_gc_pass,
        database,
        root,
        runtime.index_gc_seen,
        grace_seconds=settings.ai_index_gc_grace_seconds,
        now=now,
        runtime=runtime,
    )


async def run_worker(settings: Settings | None = None, *, once: bool = False) -> None:
    config = settings or Settings()
    if config.ai_environment != "local_dev" and config.document_mode == "local_dev":
        raise ValueError("DOCUMENT_MODE=local_dev requires AI_ENVIRONMENT=local_dev")
    database = Database(config)
    runtime = RagRuntime(config, database=database, process_role="worker")
    try:
        async with httpx.AsyncClient(
            timeout=config.ai_dependency_timeout_seconds, trust_env=False
        ) as http:
            core = CoreClient(http, config)
            document: DocumentPort = (
                LocalDevDocumentClient({}, {})
                if config.document_mode == "local_dev"
                else HttpDocumentClient(http, config)
            )
            learning = HttpLearningClient(http, config)
            if once:
                try:
                    await run_worker_cycle(
                        database,
                        runtime,
                        core,
                        document,
                        learning,
                        uuid4().hex,
                        stale_after_seconds=config.ai_stale_operation_seconds,
                        max_job_recoveries=config.ai_max_job_recoveries,
                    )
                    logger.info("worker_cycle_completed")
                except Exception as exc:  # noqa: BLE001 - worker supervisor boundary.
                    logger.error("worker_cycle_failed", extra=error_fields(exc))
                if config.ai_model_idle_unload_seconds > 0:
                    await run_in_threadpool(runtime.maybe_unload_idle_models)
                return

            async def _quiz_loop() -> None:
                while True:
                    try:
                        await run_quiz_step(
                            database, runtime, core, document, learning, uuid4().hex
                        )
                        logger.info("worker_cycle_completed")
                    except Exception as exc:  # noqa: BLE001 - worker supervisor boundary.
                        logger.error("worker_cycle_failed", extra=error_fields(exc))
                    await asyncio.sleep(config.ai_worker_poll_seconds)

            async def _index_loop() -> None:
                while True:
                    try:
                        await run_index_step(database, runtime, document, uuid4().hex)
                    except Exception as exc:  # noqa: BLE001 - worker supervisor boundary.
                        logger.error("worker_cycle_failed", extra=error_fields(exc))
                    await asyncio.sleep(config.ai_worker_poll_seconds)

            async def _maintenance_loop() -> None:
                while True:
                    try:
                        await run_in_threadpool(
                            recover_stale_state,
                            database,
                            config.ai_stale_operation_seconds,
                            max_job_recoveries=config.ai_max_job_recoveries,
                        )
                        await run_export_step(
                            database, core, document, learning, uuid4().hex
                        )
                        await run_compaction_step(
                            database, runtime, document, uuid4().hex
                        )
                    except Exception as exc:  # noqa: BLE001 - worker supervisor boundary.
                        logger.error("worker_cycle_failed", extra=error_fields(exc))
                    if config.ai_model_idle_unload_seconds > 0:
                        await run_in_threadpool(runtime.maybe_unload_idle_models)
                    await asyncio.sleep(config.ai_worker_poll_seconds)

            await asyncio.gather(_quiz_loop(), _index_loop(), _maintenance_loop())
    finally:
        await runtime.close()
        database.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the AI service background worker.")
    parser.add_argument("--once", action="store_true", help="Run a single worker cycle and exit.")
    args = parser.parse_args()
    logging.config.dictConfig(server_log_config())
    asyncio.run(run_worker(once=args.once))


if __name__ == "__main__":
    main()
