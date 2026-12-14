"""Render or deploy isolated MVP migration jobs; never execute migrations.

Only secret references are accepted. Apply remains an operator action after the
billing, quota and isolation gates have been independently verified.
"""

from __future__ import annotations

import argparse
import re
import shlex
from dataclasses import dataclass

from tasks.testing.gcloud_cli import run_gcloud

PROJECT = "lumi-mvp-se2026-20261205"
SERVICES = ("core", "document", "learning", "notification", "ai")
SCHEDULER_SERVICE_ACCOUNTS = {
    service: ("lumi-mvp-notification-sched" if service == "notification" else f"lumi-mvp-{service}-scheduler")
    for service in SERVICES
}
_REGION = re.compile(r"^[a-z]+(?:-[a-z0-9]+)+[0-9]$")
_IMAGE = re.compile(r"^[a-z0-9.-]+-docker\.pkg\.dev/[^\s@]+@sha256:[0-9a-f]{64}$")


def runtime_database_secret_name(service: str) -> str:
    if service == "learning":
        return "lumi-mvp-learning-v2-database-url"
    return f"lumi-mvp-{service}-database-url"


def migration_secret_name(service: str) -> str:
    if service == "learning":
        return "lumi-mvp-learning-v2-migration-database-url"
    return f"lumi-mvp-{service}-migration-database-url"


@dataclass(frozen=True)
class MigrationJob:
    service: str
    image: str

    def command(self, region: str) -> list[str]:
        if self.service not in SERVICES or not _REGION.fullmatch(region):
            raise ValueError("Invalid service or Cloud Run region")
        if not _IMAGE.fullmatch(self.image):
            raise ValueError("Image must use an immutable Artifact Registry digest")
        variable = "DATABASE_URL" if self.service == "core" else f"{self.service.upper()}_DATABASE_URL"
        secret = migration_secret_name(self.service)
        identity = f"lumi-mvp-migration@{PROJECT}.iam.gserviceaccount.com"
        return [
            "gcloud", "run", "jobs", "deploy", f"lumi-mvp-{self.service}-migration",
            "--project", PROJECT, "--region", region, "--image", self.image,
            "--service-account", identity, "--command", "python",
            "--args=-m,alembic,upgrade,head", "--set-secrets", f"{variable}={secret}:latest",
            "--max-retries", "0", "--task-timeout", "600s", "--tasks", "1",
            "--parallelism", "1", "--cpu", "1", "--memory", "512Mi", "--quiet",
        ]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--region", required=True)
    parser.add_argument("--service", choices=SERVICES, required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--billing-quota-and-isolation-verified", action="store_true")
    parser.add_argument("--migration-identity-and-secret-verified", action="store_true")
    args = parser.parse_args()
    command = MigrationJob(args.service, args.image).command(args.region)
    if not args.apply:
        print(shlex.join(command))
        return
    if not (args.billing_quota_and_isolation_verified and args.migration_identity_and_secret_verified):
        parser.error("Apply requires verified billing/quota/isolation and migration identity/secret gates")
    run_gcloud(command, check=True, timeout=180)


if __name__ == "__main__":
    main()
