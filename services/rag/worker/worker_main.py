"""Dedicated background ingestion worker entry point (separated from rag-api)."""

from __future__ import annotations

import logging
import signal
import threading

from services.rag.serving.live_loader import resolve_runtime_encoder
from services.rag.worker.bootstrap import Runtime
from services.rag.worker.logging import configure_worker_logging

LOGGER = logging.getLogger("services.rag.worker.main")


def main() -> None:
    configure_worker_logging()
    stop_event = threading.Event()

    def _handle_signal(signum, _frame) -> None:
        LOGGER.info("Received signal %s; shutting down rag-worker gracefully", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    runtime = Runtime(
        encoder=resolve_runtime_encoder(None),
        enable_workers=True,
    )
    runtime.start()
    LOGGER.info("rag-worker started with %d worker threads", len(runtime.manager.threads))
    try:
        while not stop_event.wait(timeout=1.0):
            pass
    finally:
        runtime.stop()
        LOGGER.info("rag-worker stopped cleanly")


if __name__ == "__main__":
    main()
