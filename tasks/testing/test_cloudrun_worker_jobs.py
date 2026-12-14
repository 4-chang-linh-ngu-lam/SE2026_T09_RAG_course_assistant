import json

import pytest
import yaml

from tasks.testing.cloudrun_migration_jobs import SERVICES
from tasks.testing.cloudrun_worker_jobs import WORKERS, WorkerJob

IMAGE = "asia-southeast1-docker.pkg.dev/project/repo/worker@sha256:" + "a" * 64


def _env(service):
    prefixes = {"core": "", "document": "DOCUMENT_", "learning": "LEARNING_", "notification": "NOTIFICATION_", "ai": ""}
    task_names = {"core": "CORE_CLOUD_TASKS", "document": "DOCUMENT_CLOUD_TASKS", "learning": "LEARNING_CLOUD_TASKS", "notification": "NOTIFICATION_CLOUD_TASKS", "ai": "AI_CLOUD_TASKS"}
    task_enable = {
        "core": "CORE_CLOUD_TASKS_DISPATCH_ENABLED", "document": "DOCUMENT_CLOUD_TASKS_DISPATCH_ENABLED",
        "learning": "LEARNING_CLOUD_TASKS_DISPATCH_ENABLED", "notification": "NOTIFICATION_CLOUD_TASKS_DISPATCH_ENABLED",
        "ai": "AI_CLOUD_TASKS_ENABLED",
    }[service]
    prefix = prefixes[service]
    jwt_prefix = "" if service in {"core", "ai"} else prefix
    values = {
        f"{prefix}CLOUD_RUN_IAM_AUTH_ENABLED" if prefix else "CLOUD_RUN_IAM_AUTH_ENABLED": "true",
        task_enable: "true",
        f"{jwt_prefix}SERVICE_JWT_PRIVATE_KEY_FILE": "/var/run/lumi/service-jwt.pem",
        f"{jwt_prefix}SERVICE_JWT_TRUSTED_KEYS_JSON": json.dumps({"trusted-key": {
            "issuer": f"urn:lumi:service:{service}", "subject": service,
            "public_key_pem": "-----BEGIN PUBLIC KEY-----\\nTEST\\n-----END PUBLIC KEY-----",
            "audiences": [service], "scopes": [f"{service}:test"],
        }}),
    }
    values.update({f"{task_names[service]}_{key}": value for key, value in {
        "PROJECT": "lumi-mvp-se2026-20261205", "REGION": "asia-southeast1",
        "QUEUE": f"lumi-mvp-{service}-tasks", "WORKER_JOB": f"lumi-mvp-{service}-worker",
        "INVOKER_SERVICE_ACCOUNT": f"lumi-mvp-{service}@lumi-mvp-se2026-20261205.iam.gserviceaccount.com",
    }.items()})
    if service == "document":
        values.update({"DOCUMENT_STORAGE_BACKEND":"gcs", "DOCUMENT_GCS_BUCKET_NAME":"lumi-mvp-documents",
                       "DOCUMENT_MALWARE_SCANNER_MODE":"on_demand",
                       "DOCUMENT_MALWARE_SIGNATURES_BUCKET":"lumi-mvp-clamav-signatures"})
    if service == "ai":
        values.update({
            "AI_INDEX_STORAGE_BACKEND": "gcs",
            "AI_INDEX_GCS_BUCKET_NAME": "lumi-mvp-ai-artifacts",
            "AI_INDEX_ROOT": "/var/lib/lumi-ai-index",
            "AI_INDEX_GCS_PREFIX": "rag/indexes",
            "AI_BUDGET_LEDGER_BACKEND": "postgres",
            "AI_OCR_BACKEND": "disabled",
            "LLM_API_KEY_FILE": "/run/secrets/ai-openrouter.key",
            "AI_EMBEDDING_EXTERNAL_API_KEY_FILE": "/run/secrets/ai-openrouter.key",
            "AI_RERANKER_EXTERNAL_API_KEY_FILE": "/run/secrets/ai-openrouter.key",
            "AI_OCR_EXTERNAL_API_KEY_FILE": "/run/secrets/ai-openrouter.key",
        })
    return values


@pytest.mark.parametrize("service", SERVICES)
def test_worker_jobs_are_one_shot_and_use_immutable_state(tmp_path, service):
    env = tmp_path / "worker.yaml"
    env.write_text(yaml.safe_dump(_env(service)), encoding="utf-8")
    command = WorkerJob(service, IMAGE, "asia-southeast1", env).command()
    assert command[4] == f"lumi-mvp-{service}-worker"
    assert command[command.index("--tasks") + 1] == "1"
    assert command[command.index("--parallelism") + 1] == "1"
    assert command[command.index("--max-retries") + 1] == "0"
    assert f"--args=-m,{WORKERS[service][0]},--once" in command
    database_secret = (
        "lumi-mvp-learning-v2-database-url"
        if service == "learning"
        else f"lumi-mvp-{service}-database-url"
    )
    assert database_secret + ":latest" in " ".join(command)
    if service == "ai":
        secret_flags = command[command.index("--set-secrets") + 1]
        assert secret_flags.count("/run/secrets/ai-openrouter.key=") == 1
        assert "/run/secrets/ai-openrouter.key=lumi-mvp-ai-openrouter-key:latest" in secret_flags
        volume = command[command.index("--add-volume") + 1]
        assert "bucket=lumi-mvp-ai-artifacts" in volume
        assert "mount-options=only-dir=rag/indexes" in volume
        mount = command[command.index("--add-volume-mount") + 1]
        assert mount == "volume=ai-index,mount-path=/var/lib/lumi-ai-index"
    if service == "core":
        secrets = " ".join(command)
        assert "lumi-mvp-core-user-jwt-secret:latest" in secrets
        assert "SMTP_USERNAME=lumi-mvp-smtp-username:latest" in secrets
        assert "SMTP_PASSWORD=lumi-mvp-smtp-password:latest" in secrets


def test_worker_rejects_mutable_image(tmp_path):
    env = tmp_path / "worker.yaml"
    env.write_text("{}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="immutable"):
        WorkerJob("ai", "ai:latest", "asia-southeast1", env).command()


def test_core_notification_only_job_omits_credential_delivery(tmp_path):
    env = tmp_path / "core.yaml"
    env.write_text(yaml.safe_dump(_env("core")), encoding="utf-8")
    command = WorkerJob(
        "core", IMAGE, "asia-southeast1", env, notifications_only=True
    ).command()

    assert "--args=-m,app.background_worker,--once,--notifications-only" in command
    secret_flags = command[command.index("--set-secrets") + 1]
    assert "SECRET_KEY=" not in secret_flags
    assert "SMTP_PASSWORD=" not in secret_flags


@pytest.mark.parametrize("service", SERVICES)
def test_reconciliation_job_is_bounded_and_uses_durable_cli(tmp_path, service):
    env = tmp_path / "worker.yaml"
    env.write_text(yaml.safe_dump(_env(service)), encoding="utf-8")
    command = WorkerJob(service, IMAGE, "asia-southeast1", env, kind="reconcile").command()
    assert command[4] == f"lumi-mvp-{service}-reconcile"
    args = next(argument for argument in command if argument.startswith("--args="))
    if service == "learning":
        assert args == "--args=-m,app.background_worker,--once"
    else:
        assert "reconcile_tasks" in args
        assert "--limit,100" in args
    assert command[command.index("--max-retries") + 1] == "0"
    if service == "ai":
        assert "--add-volume" not in command
