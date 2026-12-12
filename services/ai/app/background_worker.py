import argparse
import asyncio
import logging.config
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
from lumi_service_auth import cloud_run_iam_auth
from sqlalchemy import func, update
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from app.common.db import Database
from app.common.errors import AppError
from app.common.logging import logger, server_log_config
from app.config import Settings
from app.integrations.core_client import CoreClient
from app.integrations.document_client import (
    DocumentPort,
    HttpDocumentClient,
    LocalDevDocumentClient,
)
from app.integrations.learning_client import HttpLearningClient, LearningPort
from app.modules.indexing.ingestion import process_next_ingestion_job, recover_stale_ingestion_jobs
from app.modules.indexing.recovery import (
    process_next_index_recovery_job,
    recover_stale_index_recovery_jobs,
)
from app.modules.learning_jobs.worker import process_next_learning_job, recover_stale_learning_jobs
from app.modules.quiz.models import JobStatus, QuizJob
from app.modules.tutor.models import Message, MessageRole, MessageStatus
from app.runtime.openrouter_budget import create_external_ai_budget
from app.runtime.rag_runtime import RagRuntime


def recover_stale_state(database: Database, stale_after_seconds: int = 300) -> dict[str, int]:
    """Fail orphaned streaming tutor replies and requeue stalled running quiz jobs."""
    now = datetime.now(UTC)
    cutoff = now - timedelta(seconds=stale_after_seconds)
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
        job_ids = list(
            session.scalars(
                update(QuizJob)
                .where(
                    QuizJob.status == JobStatus.RUNNING,
                    QuizJob.updated_at <= cutoff,
                )
                .values(status=JobStatus.QUEUED, run_id=None, error_code=None, updated_at=now)
                .returning(QuizJob.id)
            ).all()
        )
    if message_ids or job_ids:
        logger.info("stale_state_recovered")
    if job_ids:
        logger.info("quiz_job_recovered")
    return {"stale_messages": len(message_ids), "recovered_jobs": len(job_ids)}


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
    http: httpx.AsyncClient | None = None,
) -> dict[str, int]:
    recovered = await run_in_threadpool(recover_stale_state, database, stale_after_seconds)
    ingestion_recovered = await run_in_threadpool(
        recover_stale_ingestion_jobs, database, stale_after_seconds
    )
    learning_jobs_recovered = await run_in_threadpool(
        recover_stale_learning_jobs, database, stale_after_seconds
    )
    index_recoveries_recovered = await run_in_threadpool(
        recover_stale_index_recovery_jobs, database, stale_after_seconds
    )
    ingestion_counts = {"ingestion_completed": 0, "ingestion_failed": 0, "ingestion_retried": 0}
    if http is not None and runtime.settings.document_mode == "http":
        ingestion_counts = await process_next_ingestion_job(
            database, runtime, runtime.settings, http, correlation_id
        )
    learning_job_counts = await process_next_learning_job(
        database, runtime, core, document, correlation_id
    )
    index_recovery_counts = await process_next_index_recovery_job(
        database, runtime, document, correlation_id
    )

    export_counts = {"exports_sent": 0, "exports_blocked": 0}
    return {
        **recovered,
        "ingestion_recovered": ingestion_recovered,
        "learning_jobs_recovered": learning_jobs_recovered,
        "index_recoveries_recovered": index_recoveries_recovered,
        **ingestion_counts,
        **learning_job_counts,
        **index_recovery_counts,
        "jobs_completed": learning_job_counts["learning_jobs_completed"],
        "jobs_failed": learning_job_counts["learning_jobs_failed"],
        **export_counts,
    }


async def run_worker(settings: Settings | None = None, *, once: bool = False) -> None:
    config = settings or Settings()
    if config.ai_environment != "local_dev" and config.document_mode == "local_dev":
        raise ValueError("DOCUMENT_MODE=local_dev requires AI_ENVIRONMENT=local_dev")
    database = Database(config)
    runtime = RagRuntime(
        config, openrouter_budget=create_external_ai_budget(config, database=database)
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
            while True:
                try:
                    await run_worker_cycle(
                        database,
                        runtime,
                        core,
                        document,
                        learning,
                        str(uuid4()),
                        stale_after_seconds=config.ai_stale_operation_seconds,
                        http=http,
                    )
                    logger.info("worker_cycle_completed")
                except asyncio.CancelledError:
                    raise
                except (
                    AppError,
                    httpx.HTTPError,
                    OSError,
                    SQLAlchemyError,
                    RuntimeError,
                    ValueError,
                    TypeError,
                ):
                    logger.error("worker_cycle_failed")
                if once:
                    break
                await asyncio.sleep(config.ai_worker_poll_seconds)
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
