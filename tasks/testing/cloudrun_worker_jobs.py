"""Render bounded Cloud Run worker job deploy commands for MVP review."""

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
from tasks.testing.cloudrun_service_env import validate_service_environment
from tasks.testing.gcloud_cli import run_gcloud

WORKERS = {
    "core": ("app.background_worker", "--once"),
    "document": ("document_service.worker_main", "--once"),
    "learning": ("app.background_worker", "--once"),
    "notification": ("notification_service.worker_main", "--once"),
    "ai": ("app.background_worker", "--once"),
}
RECONCILIERS = {
    "core": ("app.reconcile_tasks", ("--limit", "100")),
    "document": ("document_service.reconcile_tasks", ("--limit", "100")),
    "learning": ("app.background_worker", ("--once",)),
    "notification": ("notification_service.reconcile_tasks", ("--limit", "100")),
    "ai": ("app.reconcile_tasks", ("--limit", "100")),
}


@dataclass(frozen=True)
class WorkerJob:
    service: str
    image: str
    region: str
    environment_file: Path
    kind: str = "worker"
    notifications_only: bool = False

    def command(self) -> list[str]:
        if self.service not in SERVICES or not _REGION.fullmatch(self.region):
            raise ValueError("Invalid worker service or Cloud Run region")
        if not _IMAGE.fullmatch(self.image):
            raise ValueError("Worker images must use immutable Artifact Registry digests")
        environment = validate_service_environment(self.service, self.environment_file)
        if self.kind not in {"worker", "reconcile"}:
            raise ValueError("Invalid Cloud Run job kind")
        if self.notifications_only and (self.service != "core" or self.kind != "worker"):
            raise ValueError("Notifications-only mode is available only for the Core worker")
        module, mode = WORKERS[self.service]
        if self.kind == "reconcile":
            module, arguments = RECONCILIERS[self.service]
            job_name = f"lumi-mvp-{self.service}-reconcile"
        else:
            arguments = (mode, "--notifications-only") if self.notifications_only else (mode,)
            job_name = f"lumi-mvp-{self.service}-worker"
        command_args = ("-m", module, *arguments)
        database_variable = "DATABASE_URL" if self.service == "core" else f"{self.service.upper()}_DATABASE_URL"
        database_secret = runtime_database_secret_name(self.service)
        secrets = [
            f"{database_variable}={database_secret}:latest",
            f"/var/run/lumi/service-jwt.pem=lumi-mvp-{self.service}-service-jwt-key:latest",
        ]
        if self.service == "core" and not self.notifications_only:
            secrets.extend(
                [
                    "SECRET_KEY=lumi-mvp-core-user-jwt-secret:latest",
                    "SMTP_USERNAME=lumi-mvp-smtp-username:latest",
                    "SMTP_PASSWORD=lumi-mvp-smtp-password:latest",
                ]
            )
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
                    secrets.append(f"{mount_path}={secret_name}:latest")
        secrets = list(dict.fromkeys(secrets))
        command = [
            "gcloud", "run", "jobs", "deploy", job_name,
            "--project", PROJECT, "--region", self.region, "--image", self.image,
            "--service-account", f"lumi-mvp-{self.service}@{PROJECT}.iam.gserviceaccount.com",
            "--command", "python", f"--args={','.join(command_args)}",
            "--env-vars-file", str(self.environment_file), "--set-secrets", ",".join(secrets),
            "--tasks", "1", "--parallelism", "1", "--max-retries", "0",
            "--task-timeout", "600s", "--quiet",
        ]
        if self.service == "ai" and self.kind == "worker":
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--service", choices=SERVICES, required=True)
    parser.add_argument("--kind", choices=("worker", "reconcile"), default="worker")
    parser.add_argument("--notifications-only", action="store_true")
    parser.add_argument("--image", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--environment-file", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--billing-quota-and-isolation-verified", action="store_true")
    parser.add_argument("--secret-versions-and-iam-verified", action="store_true")
    args = parser.parse_args()
    command = WorkerJob(
        args.service,
        args.image,
        args.region,
        args.environment_file,
        args.kind,
        args.notifications_only,
    ).command()
    if args.apply and not (
        args.billing_quota_and_isolation_verified and args.secret_versions_and_iam_verified
    ):
        parser.error("Apply requires verified billing/quota/isolation and secret/IAM gates")
    if args.apply:
        run_gcloud(command, check=True, timeout=180)
    else:
        print(shlex.join(command))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
