"""Render a bounded Cloud Run Job that refreshes the GCS signature snapshot."""

from __future__ import annotations

import argparse
import shlex
from pathlib import Path

from tasks.testing.cloudrun_migration_jobs import _IMAGE, _REGION, PROJECT
from tasks.testing.gcloud_cli import run_gcloud


def command(image: str, region: str, environment_file: Path) -> list[str]:
    if not _IMAGE.fullmatch(image):
        raise ValueError("ClamAV refresh image must use an immutable Artifact Registry digest")
    if not _REGION.fullmatch(region):
        raise ValueError("Invalid Cloud Run region")
    if not Path(environment_file).is_file():
        raise ValueError("A configuration-only ClamAV environment file is required")
    return [
        "gcloud", "run", "jobs", "deploy", "lumi-mvp-clamav-refresh",
        "--project", PROJECT, "--region", region, "--image", image,
        "--service-account", f"lumi-mvp-clamav-refresh@{PROJECT}.iam.gserviceaccount.com",
        "--command", "python",
        "--args=-m,document_service.refresh_clamav_signatures,--timeout,300",
        "--env-vars-file", str(environment_file),
        "--tasks", "1", "--parallelism", "1", "--max-retries", "0",
        "--task-timeout", "600s", "--cpu", "1", "--memory", "2Gi", "--quiet",
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--environment-file", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--billing-quota-and-isolation-verified", action="store_true")
    args = parser.parse_args()
    plan = command(args.image, args.region, args.environment_file)
    if args.apply and not args.billing_quota_and_isolation_verified:
        parser.error("Apply requires verified billing, quota and isolation gates")
    if args.apply:
        run_gcloud(plan, check=True, timeout=180)
    else:
        print(shlex.join(plan))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
