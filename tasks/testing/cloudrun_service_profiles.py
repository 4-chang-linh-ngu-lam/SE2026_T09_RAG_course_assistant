"""Render private Cloud Run backend deploy commands for MVP review.

This tool only prints commands. It cannot deploy, create IAM bindings, or validate
cloud accounts. The separate environment file must contain configuration only.
"""

from __future__ import annotations

import argparse
import shlex
from dataclasses import dataclass
from pathlib import Path

from tasks.testing.cloudrun_migration_jobs import _IMAGE, _REGION, PROJECT, SERVICES

PORTS = {"core": 8000, "document": 8100, "learning": 8200, "notification": 8300, "ai": 8001}
MEMORY = {"core": "512Mi", "document": "1Gi", "learning": "512Mi", "notification": "512Mi", "ai": "1Gi"}


@dataclass(frozen=True)
class ServiceProfile:
    service: str
    image: str
    region: str
    environment_file: Path

    def command(self) -> list[str]:
        if self.service not in SERVICES or not _REGION.fullmatch(self.region):
            raise ValueError("Invalid service or region")
        if not _IMAGE.fullmatch(self.image):
            raise ValueError("Image must use an immutable Artifact Registry digest")
        if not self.environment_file.is_file():
            raise ValueError("An existing configuration-only environment file is required")
        identity = f"lumi-mvp-{self.service}@{PROJECT}.iam.gserviceaccount.com"
        database_variable = "DATABASE_URL" if self.service == "core" else f"{self.service.upper()}_DATABASE_URL"
        secret_refs = [
            f"{database_variable}=lumi-mvp-{self.service}-database-url:latest",
            f"/var/run/lumi/service-jwt.pem=lumi-mvp-{self.service}-service-jwt-key:latest",
        ]
        if self.service == "core":
            secret_refs.extend([
                "SECRET_KEY=lumi-mvp-core-user-jwt-secret:latest",
                "SMTP_PASSWORD=lumi-mvp-smtp-password:latest",
            ])
        command = [
            "gcloud", "run", "deploy", f"lumi-mvp-{self.service}",
            "--project", PROJECT, "--region", self.region, "--image", self.image,
            "--service-account", identity, "--no-allow-unauthenticated",
            "--port", str(PORTS[self.service]), "--min-instances", "0", "--max-instances", "1",
            "--cpu", "1", "--memory", MEMORY[self.service], "--cpu-throttling",
            "--timeout", "300s", "--env-vars-file", str(self.environment_file),
            "--set-secrets", ",".join(secret_refs), "--quiet",
        ]
        if self.service == "document":
            command.append("--use-http2")
        return command


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--service", choices=SERVICES, required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--environment-file", type=Path, required=True)
    args = parser.parse_args()
    command = ServiceProfile(args.service, args.image, args.region, args.environment_file).command()
    print(shlex.join(command))


if __name__ == "__main__":
    main()
