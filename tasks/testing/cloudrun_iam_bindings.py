"""Render least-scope Cloud Run invoker and Cloud Tasks token bindings.

This prints commands by default. Apply requires independently verified billing,
quota and environment-isolation gates and only targets lumi-mvp resources.
"""

from __future__ import annotations

import argparse
import re
import shlex

from tasks.testing.cloudrun_migration_jobs import (
    PROJECT,
    SCHEDULER_SERVICE_ACCOUNTS,
    SERVICES,
)
from tasks.testing.gcloud_cli import run_gcloud

PROJECT_NUMBER = re.compile(r"^[0-9]{6,20}$")
BUCKET = re.compile(r"^[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]$")
SERVICE_CALLERS = {
    "core": ("gateway", "document", "learning", "notification", "ai"),
    "document": ("gateway", "learning", "ai"),
    "learning": ("gateway", "ai", "notification"),
    "notification": ("gateway", "core", "learning"),
    "ai": ("gateway", "document", "learning"),
}
RUNTIME_SECRETS = {
    "core": ("core-database-url", "core-service-jwt-key", "core-user-jwt-secret", "smtp-username", "smtp-password"),
    "document": ("document-database-url", "document-service-jwt-key"),
    "learning": ("learning-database-url", "learning-service-jwt-key"),
    "notification": ("notification-database-url", "notification-service-jwt-key"),
    "ai": ("ai-database-url", "ai-service-jwt-key"),
}


def render_bindings(
    project_number: str,
    *,
    documents_bucket: str = "lumi-mvp-documents",
    ai_artifacts_bucket: str = "lumi-mvp-ai-artifacts",
    clamav_signatures_bucket: str = "lumi-mvp-clamav-signatures",
    include_ai_provider_secrets: bool = False,
) -> list[list[str]]:
    if not PROJECT_NUMBER.fullmatch(project_number):
        raise ValueError("A numeric GCP project number is required")
    buckets = (documents_bucket, ai_artifacts_bucket, clamav_signatures_bucket)
    if len(set(buckets)) != len(buckets) or any(not BUCKET.fullmatch(bucket) for bucket in buckets):
        raise ValueError("Use unique, valid, MVP-specific storage bucket names")
    commands = []
    for target, callers in SERVICE_CALLERS.items():
        for caller in callers:
            commands.append([
                "gcloud", "run", "services", "add-iam-policy-binding", f"lumi-mvp-{target}",
                "--project", PROJECT, "--region", "asia-southeast1",
                "--member", f"serviceAccount:lumi-mvp-{caller}@{PROJECT}.iam.gserviceaccount.com",
                "--role", "roles/run.invoker", "--quiet",
            ])
    for service, secrets in RUNTIME_SECRETS.items():
        runtime = f"lumi-mvp-{service}@{PROJECT}.iam.gserviceaccount.com"
        for secret in secrets:
            commands.append([
                "gcloud", "secrets", "add-iam-policy-binding", f"lumi-mvp-{secret}",
                "--project", PROJECT, "--member", f"serviceAccount:{runtime}",
                "--role", "roles/secretmanager.secretAccessor", "--quiet",
            ])
    if include_ai_provider_secrets:
        for secret in (
            "lumi-mvp-ai-llm-provider-key", "lumi-mvp-ai-embedding-provider-key",
            "lumi-mvp-ai-reranker-provider-key", "lumi-mvp-ai-ocr-provider-key",
        ):
            commands.append([
                "gcloud", "secrets", "add-iam-policy-binding", secret,
                "--project", PROJECT,
                "--member", f"serviceAccount:lumi-mvp-ai@{PROJECT}.iam.gserviceaccount.com",
                "--role", "roles/secretmanager.secretAccessor", "--quiet",
            ])
    for bucket, service, role in (
        (documents_bucket, "document", "roles/storage.objectUser"),
        (ai_artifacts_bucket, "ai", "roles/storage.objectUser"),
        (clamav_signatures_bucket, "document", "roles/storage.objectViewer"),
        (clamav_signatures_bucket, "clamav-refresh", "roles/storage.objectUser"),
    ):
        commands.append([
            "gcloud", "storage", "buckets", "add-iam-policy-binding", f"gs://{bucket}",
            "--project", PROJECT, "--member",
            f"serviceAccount:lumi-mvp-{service}@{PROJECT}.iam.gserviceaccount.com",
            "--role", role, "--quiet",
        ])
    for service in SERVICES:
        commands.append([
            "gcloud", "secrets", "add-iam-policy-binding", f"lumi-mvp-{service}-migration-database-url",
            "--project", PROJECT, "--member",
            f"serviceAccount:lumi-mvp-migration@{PROJECT}.iam.gserviceaccount.com",
            "--role", "roles/secretmanager.secretAccessor", "--quiet",
        ])
        commands.append([
            "gcloud", "tasks", "queues", "add-iam-policy-binding", f"lumi-mvp-{service}-tasks",
            "--project", PROJECT, "--location", "asia-southeast1",
            "--member", f"serviceAccount:lumi-mvp-{service}@{PROJECT}.iam.gserviceaccount.com",
            "--role", "roles/cloudtasks.enqueuer", "--quiet",
        ])
    for source in SERVICES:
        commands.append([
            "gcloud", "run", "jobs", "add-iam-policy-binding", f"lumi-mvp-{source}-worker",
            "--project", PROJECT, "--region", "asia-southeast1",
            "--member", f"serviceAccount:lumi-mvp-{source}@{PROJECT}.iam.gserviceaccount.com",
            "--role", "roles/run.invoker", "--quiet",
        ])
        commands.append([
            "gcloud", "iam", "service-accounts", "add-iam-policy-binding",
            f"lumi-mvp-{source}@{PROJECT}.iam.gserviceaccount.com", "--project", PROJECT,
            "--member", f"serviceAccount:service-{project_number}@gcp-sa-cloudtasks.iam.gserviceaccount.com",
            "--role", "roles/iam.serviceAccountUser", "--quiet",
        ])
        scheduler_identity = f"{SCHEDULER_SERVICE_ACCOUNTS[source]}@{PROJECT}.iam.gserviceaccount.com"
        commands.append([
            "gcloud", "run", "jobs", "add-iam-policy-binding", f"lumi-mvp-{source}-reconcile",
            "--project", PROJECT, "--region", "asia-southeast1",
            "--member", f"serviceAccount:{scheduler_identity}",
            "--role", "roles/run.invoker", "--quiet",
        ])
        commands.append([
            "gcloud", "iam", "service-accounts", "add-iam-policy-binding", scheduler_identity,
            "--project", PROJECT,
            "--member", f"serviceAccount:service-{project_number}@gcp-sa-cloudscheduler.iam.gserviceaccount.com",
            "--role", "roles/iam.serviceAccountUser", "--quiet",
        ])
    return commands


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-number", required=True)
    parser.add_argument("--documents-bucket", default="lumi-mvp-documents")
    parser.add_argument("--ai-artifacts-bucket", default="lumi-mvp-ai-artifacts")
    parser.add_argument("--clamav-signatures-bucket", default="lumi-mvp-clamav-signatures")
    parser.add_argument("--include-ai-provider-secrets", action="store_true")
    parser.add_argument("--ai-provider-model-budget-approved", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--billing-quota-and-isolation-verified", action="store_true")
    args = parser.parse_args()
    plan = render_bindings(
        args.project_number,
        documents_bucket=args.documents_bucket,
        ai_artifacts_bucket=args.ai_artifacts_bucket,
        clamav_signatures_bucket=args.clamav_signatures_bucket,
        include_ai_provider_secrets=args.include_ai_provider_secrets,
    )
    if args.include_ai_provider_secrets and not args.ai_provider_model_budget_approved:
        parser.error("AI provider secret IAM requires exact provider/model/budget approval")
    if args.apply and not args.billing_quota_and_isolation_verified:
        parser.error("Apply requires verified billing, quota and isolation gates")
    for command in plan:
        if args.apply:
            run_gcloud(command, check=True, timeout=120)
        else:
            print(shlex.join(command))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
