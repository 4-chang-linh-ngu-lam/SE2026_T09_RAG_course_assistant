"""Background worker entrypoint for durable Learning tasks."""

import argparse
import logging
import time

from learning_service.config import settings
from learning_service.db import database
from learning_service.notification_client import NotificationEventClient
from learning_service.workers import (
    AiJobWorker,
    dispatch_outbox_once,
    recover_expired_leases,
    submit_expired_attempts_once,
)

logger = logging.getLogger("learning.worker")


def run_once(worker: AiJobWorker, notification: NotificationEventClient) -> bool:
    factory = database.session_factory()
    with factory() as session:
        recovered = recover_expired_leases(session)
        processed = worker.execute_once(session)
        notified = dispatch_outbox_once(session, notification.dispatch)
        expired = submit_expired_attempts_once(session)
    return bool(recovered or processed or notified or expired)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the Learning background worker.")
    parser.add_argument("--once", action="store_true", help="Run one bounded claim cycle and exit.")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    worker = AiJobWorker(settings)
    notification = NotificationEventClient(settings)
    try:
        if args.once:
            run_once(worker, notification)
            return
        while True:
            if not run_once(worker, notification):
                time.sleep(settings.worker_poll_seconds)
    except KeyboardInterrupt:
        logger.info("Learning worker stopped")
    finally:
        worker.close()
        notification.close()
        database.dispose()


if __name__ == "__main__":
    main()
