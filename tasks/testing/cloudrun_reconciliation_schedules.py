"""Render one hourly bounded reconciliation trigger for an MVP worker queue."""

from __future__ import annotations

import argparse
import re
import shlex

from tasks.testing.cloudrun_migration_jobs import (
    _REGION,
    PROJECT,
    SCHEDULER_SERVICE_ACCOUNTS,
    SERVICES,
)
from tasks.testing.gcloud_cli import run_gcloud

_CRON = re.compile(r"^[0-9*/,-]+\s+[0-9*/,-]+\s+[0-9*/,-]+\s+[0-9*/,-]+\s+[0-9*/,-]+$")
DEFAULT_SCHEDULE = "17 * * * *"


def command(service: str, project_number: str, region: str, schedule: str = DEFAULT_SCHEDULE) -> list[str]:
    if service not in SERVICES or not _REGION.fullmatch(region):
        raise ValueError("Invalid service or region")
    if not re.fullmatch(r"[0-9]{6,20}", project_number):
        raise ValueError("Numeric project number is required")
    if not _CRON.fullmatch(schedule):
        raise ValueError("Invalid Cloud Scheduler cron expression")
    job = f"lumi-mvp-{service}-reconcile"
    target = f"https://run.googleapis.com/v2/projects/{PROJECT}/locations/{region}/jobs/{job}:run"
    return [
        "gcloud", "scheduler", "jobs", "create", "http", job,
        "--project", PROJECT, "--location", region,
        "--schedule", schedule, "--time-zone", "Etc/UTC",
        "--uri", target, "--http-method", "POST", "--message-body", "{}",
        "--attempt-deadline", "60s", "--max-retry-attempts", "0",
        "--oauth-service-account-email",
        f"{SCHEDULER_SERVICE_ACCOUNTS[service]}@{PROJECT}.iam.gserviceaccount.com",
        "--oauth-token-scope", "https://www.googleapis.com/auth/cloud-platform", "--quiet",
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--service", choices=SERVICES, required=True)
    parser.add_argument("--project-number", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--schedule", default=DEFAULT_SCHEDULE)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--billing-quota-and-isolation-verified", action="store_true")
    args = parser.parse_args()
    plan = command(args.service, args.project_number, args.region, args.schedule)
    if args.apply and not args.billing_quota_and_isolation_verified:
        parser.error("Apply requires verified billing, quota and isolation gates")
    if args.apply:
        run_gcloud(plan, check=True, timeout=180)
    else:
        print(shlex.join(plan))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
