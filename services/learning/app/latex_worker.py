"""Dedicated sandboxed XeLaTeX compilation worker loop (learning-latex-worker)."""

import asyncio
from logging.config import dictConfig

from app.common.db import Database
from app.common.logging import logger, server_log_config
from app.config import Settings
from app.model_registry import load_metadata
from app.modules.exam_export.compiler import XeLaTeXCompiler
from app.modules.exam_export.service import process_next_export_job
from app.storage.blob_store import LocalFsBlobStore


async def run_latex_worker() -> None:
    settings = Settings()
    load_metadata()
    database = Database(settings)
    store = LocalFsBlobStore(settings.blob_storage_dir)
    compiler = XeLaTeXCompiler()
    try:
        logger.info("latex_worker_started")
        while True:
            processed = None
            try:
                processed = await asyncio.to_thread(
                    process_next_export_job,
                    database,
                    store,
                    compiler,
                    timeout_seconds=settings.latex_compile_timeout_seconds,
                    max_artifact_bytes=settings.exam_export_max_artifact_bytes,
                )
            except Exception:  # noqa: BLE001 - keep worker resilient without leaking payloads
                logger.exception("latex_worker_job_failed")
            if processed is None:
                await asyncio.sleep(settings.latex_worker_interval_seconds)
    finally:
        database.close()


if __name__ == "__main__":
    dictConfig(server_log_config())
    asyncio.run(run_latex_worker())
