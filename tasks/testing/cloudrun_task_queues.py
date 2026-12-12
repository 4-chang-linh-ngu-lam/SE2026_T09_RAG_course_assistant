"""Create or update rate-limited Cloud Tasks queues for isolated MVP workers."""

from __future__ import annotations

import argparse
import shlex

from tasks.testing.cloudrun_migration_jobs import _REGION, PROJECT, SERVICES
from tasks.testing.gcloud_cli import run_gcloud


def queue_command(action: str, service: str, region: str) -> list[str]:
    if action not in {"create", "update"} or service not in SERVICES or not _REGION.fullmatch(region):
        raise ValueError("Invalid MVP task queue target")
    return [
        "gcloud", "tasks", "queues", action, f"lumi-mvp-{service}-tasks",
        "--project", PROJECT, "--location", region,
        "--max-dispatches-per-second", "1", "--max-concurrent-dispatches", "1",
        "--max-attempts", "3", "--min-backoff", "5s", "--max-backoff", "300s",
        "--max-doublings", "5", "--max-retry-duration", "1800s", "--quiet",
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--service", choices=SERVICES, required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--billing-quota-and-isolation-verified", action="store_true")
    args = parser.parse_args()
    create = queue_command("create", args.service, args.region)
    update = queue_command("update", args.service, args.region)
    describe = [
        "gcloud", "tasks", "queues", "describe", f"lumi-mvp-{args.service}-tasks",
        "--project", PROJECT, "--location", args.region, "--format", "value(name)",
    ]
    if not args.apply:
        print(shlex.join(describe))
        print(shlex.join(update) + "  # if queue exists")
        print(shlex.join(create) + "  # if queue is absent")
        return 0
    if not args.billing_quota_and_isolation_verified:
        parser.error("Apply requires verified billing, quota and isolation gates")
    probe = run_gcloud(describe, check=False, capture_output=True, text=True, timeout=30)
    run_gcloud(update if probe.returncode == 0 else create, check=True, timeout=120)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
