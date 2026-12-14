"""Render private Cloud Run backend deploy commands for MVP review.

This tool only prints commands. It cannot deploy, create IAM bindings, or validate
cloud accounts. The separate environment file must contain configuration only.
"""

from __future__ import annotations

import argparse
import shlex
from dataclasses import dataclass
from pathlib import Path

from tasks.testing.cloudrun_migration_jobs import (
    _IMAGE,
    _REGION,
    PROJECT,
    SERVICES,
    runtime_database_secret_name,
)
from tasks.testing.cloudrun_service_env import (
    database_environment_name,
    service_key_file_environment_name,
    validate_service_environment,
)
from tasks.testing.gcloud_cli import run_gcloud

PORTS = {"core": 8000, "document": 8001, "learning": 8200, "notification": 8300, "ai": 8001}
MEMORY = {"core": "512Mi", "document": "4Gi", "learning": "512Mi", "notification": "512Mi", "ai": "1Gi"}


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
        environment = validate_service_environment(self.service, self.environment_file)
        identity = f"lumi-mvp-{self.service}@{PROJECT}.iam.gserviceaccount.com"
        secret_refs = [
            f"{database_environment_name(self.service)}={runtime_database_secret_name(self.service)}:latest",
            f"/var/run/lumi/service-jwt.pem=lumi-mvp-{self.service}-service-jwt-key:latest",
        ]
        if environment[service_key_file_environment_name(self.service)] != "/var/run/lumi/service-jwt.pem":
            raise ValueError("Service JWT private key path does not match the Secret Manager mount")
        if self.service == "core":
            secret_refs.extend([
                "SECRET_KEY=lumi-mvp-core-user-jwt-secret:latest",
                "SMTP_USERNAME=lumi-mvp-smtp-username:latest",
                "SMTP_PASSWORD=lumi-mvp-smtp-password:latest",
            ])
        if self.service == "ai":
            secret_files = {
                "LLM_API_KEY_FILE": ("/run/secrets/ai-openrouter.key", "lumi-mvp-ai-openrouter-key"),
                "AI_EMBEDDING_EXTERNAL_API_KEY_FILE": ("/run/secrets/ai-openrouter.key", "lumi-mvp-ai-openrouter-key"),
                "AI_RERANKER_EXTERNAL_API_KEY_FILE": ("/run/secrets/ai-openrouter.key", "lumi-mvp-ai-openrouter-key"),
                "AI_OCR_EXTERNAL_API_KEY_FILE": ("/run/secrets/ai-openrouter.key", "lumi-mvp-ai-openrouter-key"),
            }
            for variable, (mount_path, secret_name) in secret_files.items():
                if variable in environment:
                    if environment[variable] != mount_path:
                        raise ValueError(f"{variable} must use its declared Secret Manager mount path")
                    secret_refs.append(f"{mount_path}={secret_name}:latest")
        secret_refs = list(dict.fromkeys(secret_refs))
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
            command.extend(["--use-http2", "--concurrency", "1"])
        if self.service == "ai":
            command.extend(
                [
                    "--add-volume",
                    ",".join(
                        (
                            "type=cloud-storage",
                            "name=ai-index",
                            f"bucket={environment['AI_INDEX_GCS_BUCKET_NAME']}",
                            "readonly=false",
                            f"mount-options=only-dir={environment['AI_INDEX_GCS_PREFIX'].strip('/')}",
                        )
                    ),
                    "--add-volume-mount",
                    f"volume=ai-index,mount-path={environment['AI_INDEX_ROOT']}",
                ]
            )
        return command


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--service", choices=SERVICES, required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--environment-file", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--billing-quota-and-isolation-verified", action="store_true")
    parser.add_argument("--secret-versions-and-iam-verified", action="store_true")
    args = parser.parse_args()
    command = ServiceProfile(args.service, args.image, args.region, args.environment_file).command()
    if args.apply:
        if not args.billing_quota_and_isolation_verified or not args.secret_versions_and_iam_verified:
            parser.error("Apply requires verified billing/quota/isolation and secret/IAM gates")
        run_gcloud(command, check=True, timeout=300)
    else:
        print(shlex.join(command))


if __name__ == "__main__":
    main()
