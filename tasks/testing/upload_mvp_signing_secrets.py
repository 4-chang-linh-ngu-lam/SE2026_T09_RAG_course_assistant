"""Upload generated MVP signing values to pre-created Secret Manager objects.

Only file paths are passed to gcloud. The script never reads, prints or logs payloads.
Secret objects and the account gates must already be provisioned/verified.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from tasks.testing.gcloud_cli import run_gcloud

PROJECT = "lumi-mvp-se2026-20261205"
SERVICE_KEYS = ("core", "document", "learning", "notification", "ai")


def secret_files(output_dir: Path) -> list[tuple[str, Path]]:
    root = Path(output_dir).resolve(strict=True)
    files = [(f"lumi-mvp-{service}-service-jwt-key", root / "secrets" / f"{service}.key") for service in SERVICE_KEYS]
    files.append(("lumi-mvp-core-user-jwt-secret", root / "secrets" / "core-user-jwt.secret"))
    for name, path in files:
        if not path.is_file() or path.is_symlink() or path.stat().st_size == 0:
            raise ValueError(f"Generated signing file is unavailable: {path.name}")
    return files


def add_version_command(secret: str, path: Path) -> list[str]:
    if not secret.startswith("lumi-mvp-"):
        raise ValueError("Only MVP Secret Manager names are accepted")
    return [
        "gcloud", "secrets", "versions", "add", secret,
        "--project", PROJECT, "--data-file", str(path), "--quiet",
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--billing-quota-and-isolation-verified", action="store_true")
    args = parser.parse_args()
    files = secret_files(args.output_dir)
    commands = [add_version_command(name, path) for name, path in files]
    if not args.apply:
        for command in commands:
            print("gcloud secrets versions add " + command[4] + " --project " + PROJECT + " --data-file <protected-file> --quiet")
        return 0
    if not args.billing_quota_and_isolation_verified:
        parser.error("Apply requires verified billing, quota and isolation gates")
    # Preflight every destination before uploading any signing material.
    for secret, _path in files:
        run_gcloud(
            ["gcloud", "secrets", "describe", secret, "--project", PROJECT, "--quiet"],
            check=True, capture_output=True, timeout=30,
        )
    for command in commands:
        run_gcloud(command, check=True, capture_output=True, timeout=60)
    print(f"Uploaded {len(commands)} protected MVP signing Secret Manager versions.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
