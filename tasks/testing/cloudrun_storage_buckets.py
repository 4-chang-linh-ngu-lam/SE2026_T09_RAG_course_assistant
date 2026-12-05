"""Create private, uniform-access GCS buckets for the isolated MVP project."""

from __future__ import annotations

import argparse

from tasks.testing.gcloud_cli import run_gcloud

PROJECT = "lumi-mvp-se2026-20261205"
REGION = "asia-southeast1"
BUCKETS = (
    "lumi-mvp-documents",
    "lumi-mvp-ai-artifacts",
    "lumi-mvp-clamav-signatures",
)


def create_command(bucket: str) -> list[str]:
    if bucket not in BUCKETS:
        raise ValueError("Only inventory-listed MVP buckets may be created")
    return [
        "gcloud",
        "storage",
        "buckets",
        "create",
        f"gs://{bucket}",
        "--project",
        PROJECT,
        "--location",
        REGION,
        "--uniform-bucket-level-access",
        "--public-access-prevention",
        "--quiet",
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--billing-quota-and-isolation-verified", action="store_true")
    args = parser.parse_args()
    if not args.apply:
        for bucket in BUCKETS:
            print(" ".join(create_command(bucket)))
        return 0
    if not args.billing_quota_and_isolation_verified:
        parser.error("Apply requires verified billing, quota and environment isolation")
    for bucket in BUCKETS:
        probe = run_gcloud(
            [
                "gcloud",
                "storage",
                "buckets",
                "describe",
                f"gs://{bucket}",
                "--project",
                PROJECT,
                "--format",
                "value(name)",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if probe.returncode == 0:
            continue
        if "not found" not in probe.stderr.lower() and "not_found" not in probe.stderr.lower():
            raise RuntimeError(f"Cannot verify MVP bucket {bucket}; refusing to create")
        run_gcloud(create_command(bucket), check=True, timeout=90)
    print(f"Verified {len(BUCKETS)} private MVP buckets in {REGION}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
