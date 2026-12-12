"""Run one operator-triggered, bounded Core outbox reconciliation cycle."""

import argparse
import json

from lumi_service_auth.cloud_tasks import dispatch_cycle_id

from app.common.db import SessionLocal, engine
from app.common.task_dispatch import reconcile_core_outbox


def main() -> int:
    parser = argparse.ArgumentParser(description="Wake due Core outbox work once")
    parser.add_argument("--attempt", type=int, default=dispatch_cycle_id())
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args()
    try:
        with SessionLocal() as session:
            sent, failed = reconcile_core_outbox(session, attempt=args.attempt, limit=args.limit)
        print(json.dumps({"dispatched": sent, "unconfirmed": failed}, sort_keys=True))
        return 1 if failed else 0
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
