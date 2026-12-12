import argparse
import logging
import time

from notification_service.config import settings
from notification_service.db import database
from notification_service.worker import NotificationWorker


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Run the Notification delivery worker.")
    parser.add_argument("--once", action="store_true", help="Run one bounded claim cycle and exit.")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    worker = NotificationWorker(database.session_factory(), settings)
    try:
        if args.once:
            worker.execute_once()
            return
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
