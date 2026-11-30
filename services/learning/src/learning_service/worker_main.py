"""Background worker entrypoint for durable Learning tasks."""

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


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    worker = AiJobWorker(settings)
    notification = NotificationEventClient(settings)
    try:
        while True:
            factory = database.session_factory()
            with factory() as session:
                recover_expired_leases(session)
                processed = worker.execute_once(session)
                notified = dispatch_outbox_once(session, notification.dispatch)
                expired = submit_expired_attempts_once(session)
            if not processed and not notified and not expired:
                time.sleep(settings.worker_poll_seconds)
    except KeyboardInterrupt:
        logger.info("Learning worker stopped")
    finally:
        worker.close()
        notification.close()
        database.dispose()


if __name__ == "__main__":
    main()
