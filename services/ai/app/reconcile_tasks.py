"""Bounded Cloud Tasks reconciliation for durable AI ingestion jobs."""

import argparse
import json

from app.common.db import Database
from app.config import Settings
from app.runtime.task_dispatch import (
    AICloudTasksSettings,
    dispatch_cycle_id,
    reconcile_due_ingestion,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Wake due AI ingestion jobs once")
    parser.add_argument("--attempt", type=int, default=dispatch_cycle_id())
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args()
    settings = Settings()
    database = Database(settings)
    try:
        with database.SessionLocal() as session:
            dispatched, unconfirmed = reconcile_due_ingestion(
                session,
                AICloudTasksSettings(),
                attempt=args.attempt,
                stale_after_seconds=settings.ai_stale_operation_seconds,
                limit=args.limit,
            )
        print(json.dumps({"dispatched": dispatched, "unconfirmed": unconfirmed}, sort_keys=True))
        return 1 if unconfirmed else 0
    finally:
        database.close()


if __name__ == "__main__":
    raise SystemExit(main())
