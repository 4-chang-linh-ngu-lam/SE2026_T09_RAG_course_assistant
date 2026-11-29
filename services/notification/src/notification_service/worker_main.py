import logging
import time

from notification_service.config import settings
from notification_service.db import database
from notification_service.worker import NotificationWorker


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    worker = NotificationWorker(database.session_factory(), settings)
    try:
        while True:
            worked = worker.execute_once()
            if not worked:
                time.sleep(settings.worker_poll_seconds)
    except KeyboardInterrupt:
        logging.getLogger("notification.worker").info("Notification worker stopped")
    finally:
        worker.close()
        database.dispose()


if __name__ == "__main__":
    main()
