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
from lumi_service_auth import cloud_run_iam_auth
from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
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
from app.modules.indexing.ingestion import (
    process_next_ingestion_job,
    recover_stale_ingestion_jobs,
)
from app.modules.indexing.service import collect_unreferenced_generations
from app.modules.quiz.models import JobStatus, QuizJob
from app.modules.quiz.service import retry_pending_exports, run_queued_job
from app.modules.tutor.models import Message, MessageRole, MessageStatus
from app.runtime.openrouter_budget import create_openrouter_budget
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
    http: httpx.AsyncClient | None = None,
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
    ingestion_recovered = await run_in_threadpool(
        recover_stale_ingestion_jobs, database, stale_after_seconds
    )
    ingestion_counts = {
        "ingestion_completed": 0,
        "ingestion_failed": 0,
        "ingestion_retried": 0,
    }
    if http is not None and runtime.settings.document_mode == "http":
        ingestion_counts = await process_next_ingestion_job(
            database, runtime, runtime.settings, http, correlation_id
        )
    export_counts = await run_export_step(
        database, core, document, learning, correlation_id, export_limit=export_limit
    )
    await run_index_step(database, runtime, document, correlation_id)
    return {
        **recovered,
        "ingestion_recovered": ingestion_recovered,
        **ingestion_counts,
        "jobs_completed": jobs_completed,
        "jobs_failed": jobs_failed,
        **export_counts,
    }


_GC_STATE_FILENAME = ".gc_seen.json"


def _new_correlation_id() -> str:
    return str(uuid4())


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
    return removed


async def run_index_gc(database: Database, runtime: RagRuntime, *, now: float | None = None) -> int:
    """Remove unreferenced corpus generations at most once per GC interval."""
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
    )


async def run_worker(settings: Settings | None = None, *, once: bool = False) -> None:
    config = settings or Settings()
    if config.ai_environment != "local_dev" and config.document_mode == "local_dev":
        raise ValueError("DOCUMENT_MODE=local_dev requires AI_ENVIRONMENT=local_dev")
    database = Database(config)
    try:
        external_budget = create_openrouter_budget(config, database=database)
    except (OSError, ValueError, SQLAlchemyError):
        database.close()
        logger.error("worker_startup_failed")
        raise
    runtime = RagRuntime(
        config,
        database=database,
        process_role="worker",
        external_budget=external_budget,
    )
    try:
        async with httpx.AsyncClient(
            timeout=config.ai_dependency_timeout_seconds,
            trust_env=False,
            auth=cloud_run_iam_auth(
                config.cloud_run_iam_auth_enabled,
                [config.core_api_url, config.document_api_url, config.learning_api_url],
            ),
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
                        _new_correlation_id(),
                        stale_after_seconds=config.ai_stale_operation_seconds,
                        max_job_recoveries=config.ai_max_job_recoveries,
                        http=http,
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
                            database, runtime, core, document, learning, _new_correlation_id()
                        )
                        logger.info("worker_cycle_completed")
                    except Exception as exc:  # noqa: BLE001 - worker supervisor boundary.
                        logger.error("worker_cycle_failed", extra=error_fields(exc))
                    await asyncio.sleep(config.ai_worker_poll_seconds)

            async def _index_loop() -> None:
                while True:
                    try:
                        await run_index_step(database, runtime, document, _new_correlation_id())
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
                            database, core, document, learning, _new_correlation_id()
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
