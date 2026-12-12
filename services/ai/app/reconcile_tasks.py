"""Operator-triggered, bounded AI queue reconciliation."""

import argparse
import json

from lumi_service_auth.cloud_tasks import dispatch_cycle_id

from app.common.db import Database
from app.config import Settings
from app.runtime.task_dispatch import AICloudTasksSettings, reconcile_due_ai


def main() -> int:
    parser = argparse.ArgumentParser(description="Wake due AI jobs once")
    parser.add_argument("--attempt", type=int, default=dispatch_cycle_id())
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args()
    config = Settings()
    database = Database(config)
    try:
        with database.SessionLocal() as session:
            sent, failed = reconcile_due_ai(
                session, AICloudTasksSettings(), attempt=args.attempt, limit=args.limit,
                stale_after_seconds=config.ai_stale_operation_seconds,
            )
        print(json.dumps({"dispatched": sent, "unconfirmed": failed}, sort_keys=True))
        return 1 if failed else 0
    finally:
        database.close()


if __name__ == "__main__":
    raise SystemExit(main())
