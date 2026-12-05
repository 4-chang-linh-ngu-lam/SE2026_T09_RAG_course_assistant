"""Operator-triggered, bounded reconciliation for durable notification jobs."""

import argparse
import json

from lumi_service_auth.cloud_tasks import dispatch_cycle_id

from notification_service.db import database
from notification_service.task_dispatch import reconcile_due_notifications


def main() -> int:
    parser = argparse.ArgumentParser(description="Wake due durable Notification jobs once")
    parser.add_argument("--attempt", type=int, default=dispatch_cycle_id())
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args()
    try:
        with database.session_factory()() as session:
            sent, failed = reconcile_due_notifications(session, attempt=args.attempt, limit=args.limit)
        print(json.dumps({"dispatched": sent, "unconfirmed": failed}, sort_keys=True))
        return 1 if failed else 0
    finally:
        database.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
