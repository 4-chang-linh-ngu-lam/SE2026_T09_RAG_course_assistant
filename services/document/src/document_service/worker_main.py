import argparse
import asyncio
import logging

import httpx
from lumi_service_auth import cloud_run_iam_auth
from sqlalchemy.exc import SQLAlchemyError

from document_service.ai_client import AIConfigurationError, HttpAIClient, MockAIClient
from document_service.config import settings
from document_service.db import DatabaseConfigurationError, database
from document_service.ingestion_worker import IngestionWorker, SqlAlchemyIngestionStore
from document_service.runtime import create_storage_backend, create_upload_scanner
from document_service.storage.interface import StorageError
from document_service.upload_security import MalwareScannerUnavailable

_LOGGER = logging.getLogger("document_service.worker")


def build_ai_client(client: httpx.AsyncClient):
    if settings.ai_mode == "mock":
        if settings.environment not in {"development", "testing"}:
            raise AIConfigurationError("Mock AI is restricted to Development and Testing")
        return MockAIClient()
    if settings.ai_mode == "http":
        return HttpAIClient(settings, client=client)
    raise AIConfigurationError("Document AI mode is disabled")


async def _worker_loop(worker: IngestionWorker, *, once: bool = False) -> bool:
    if once:
        return await worker.run_once()
    while True:
        worked = await worker.run_once()
        if not worked:
            await asyncio.sleep(1)


async def run_worker(*, once: bool = False) -> None:
    timeout = httpx.Timeout(
        connect=min(3.0, settings.ai_timeout_seconds),
        read=settings.ai_timeout_seconds,
        write=settings.ai_timeout_seconds,
        pool=min(3.0, settings.ai_timeout_seconds),
    )
    async with httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
        auth=cloud_run_iam_auth(
            settings.cloud_run_iam_auth_enabled,
            [settings.core_api_url, settings.ai_api_url, settings.document_internal_url],
        ),
    ) as client:
        ai_client = build_ai_client(client)
        store = SqlAlchemyIngestionStore(database)
        storage = create_storage_backend(settings)
        upload_scanner = create_upload_scanner()
        if upload_scanner is None:
            raise MalwareScannerUnavailable("Document worker requires a malware scanner")
        await upload_scanner.check_ready()
        workers = [
            IngestionWorker(
                store,
                ai_client,
                settings,
                storage=storage,
                upload_scanner=upload_scanner,
            )
            for _ in range(settings.worker_max_concurrency)
        ]
        if once:
            await asyncio.gather(*(_worker_loop(worker, once=True) for worker in workers))
        else:
            async with asyncio.TaskGroup() as task_group:
                for worker in workers:
                    task_group.create_task(_worker_loop(worker))


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Document ingestion worker.")
    parser.add_argument("--once", action="store_true", help="Run one bounded claim cycle and exit.")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        asyncio.run(run_worker(once=args.once))
    except (
        AIConfigurationError,
        DatabaseConfigurationError,
        MalwareScannerUnavailable,
        SQLAlchemyError,
        StorageError,
    ):
        _LOGGER.error("Document ingestion worker could not start or reach its database/dependency")
        raise SystemExit(1) from None
    finally:
        database.dispose()


if __name__ == "__main__":
    main()
