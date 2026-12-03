"""Operator-triggered, bounded Learning job reconciliation."""

import argparse
import json

from learning_service.db import database
from learning_service.task_dispatch import reconcile_due_learning


def main() -> int:
    parser = argparse.ArgumentParser(description="Wake due Learning jobs once")
    parser.add_argument("--attempt", type=int, required=True)
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args()
    try:
        with database.session_factory()() as session:
            sent, failed = reconcile_due_learning(session, attempt=args.attempt, limit=args.limit)
        print(json.dumps({"dispatched": sent, "unconfirmed": failed}, sort_keys=True))
        return 1 if failed else 0
    finally:
        database.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
