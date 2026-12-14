import json
from pathlib import Path

import pytest
import yaml

from tasks.testing.cloudrun_service_profiles import PORTS, ServiceProfile

IMAGE = "asia-southeast1-docker.pkg.dev/example/repo/image@sha256:" + "a" * 64
FIELDS = {
    "core": ("", "CORE_CLOUD_TASKS_DISPATCH_ENABLED", "CORE_CLOUD_TASKS"),
    "document": ("DOCUMENT_", "DOCUMENT_CLOUD_TASKS_DISPATCH_ENABLED", "DOCUMENT_CLOUD_TASKS"),
    "learning": ("LEARNING_", "LEARNING_CLOUD_TASKS_DISPATCH_ENABLED", "LEARNING_CLOUD_TASKS"),
    "notification": ("NOTIFICATION_", "NOTIFICATION_CLOUD_TASKS_DISPATCH_ENABLED", "NOTIFICATION_CLOUD_TASKS"),
    "ai": ("", "AI_CLOUD_TASKS_ENABLED", "AI_CLOUD_TASKS"),
}


def _env(service):
    prefix, enabled, task_prefix = FIELDS[service]
    trust = f"{prefix}SERVICE_JWT_TRUSTED_KEYS_JSON" if service != "ai" else "SERVICE_JWT_TRUSTED_KEYS_JSON"
    key_file = f"{prefix}SERVICE_JWT_PRIVATE_KEY_FILE" if service != "ai" else "SERVICE_JWT_PRIVATE_KEY_FILE"
    iam = f"{prefix}CLOUD_RUN_IAM_AUTH_ENABLED" if prefix else "CLOUD_RUN_IAM_AUTH_ENABLED"
    values = {
        iam: "true", enabled: "true", key_file: "/var/run/lumi/service-jwt.pem",
        trust: json.dumps({"trusted-key": {
            "issuer": f"urn:lumi:service:{service}", "subject": service,
            "public_key_pem": "-----BEGIN PUBLIC KEY-----\\nTEST\\n-----END PUBLIC KEY-----",
            "audiences": [service], "scopes": [f"{service}:test"],
        }}),
    }
    values.update({f"{task_prefix}_{name}": value for name, value in {
        "PROJECT": "lumi-mvp-se2026-20261205", "REGION": "asia-southeast1",
        "QUEUE": f"lumi-mvp-{service}-tasks", "WORKER_JOB": f"lumi-mvp-{service}-worker",
        "INVOKER_SERVICE_ACCOUNT": f"lumi-mvp-{service}@lumi-mvp-se2026-20261205.iam.gserviceaccount.com",
    }.items()})
    if service == "document":
        values.update({"DOCUMENT_STORAGE_BACKEND":"gcs", "DOCUMENT_GCS_BUCKET_NAME":"lumi-mvp-documents",
                       "DOCUMENT_MALWARE_SCANNER_MODE":"on_demand",
                       "DOCUMENT_MALWARE_SIGNATURES_BUCKET":"lumi-mvp-clamav-signatures"})
    if service == "ai":
        values.update({"AI_INDEX_STORAGE_BACKEND":"gcs", "AI_INDEX_GCS_BUCKET_NAME":"lumi-mvp-ai-artifacts",
                       "AI_INDEX_ROOT":"/var/lib/lumi-ai-index", "AI_INDEX_GCS_PREFIX":"rag/indexes",
                       "AI_BUDGET_LEDGER_BACKEND":"postgres", "AI_OCR_BACKEND":"disabled"})
    return values


@pytest.mark.parametrize("service,port", PORTS.items())
def test_backend_profile_is_private_bounded_and_uses_scoped_identity(tmp_path, service, port):
    config = tmp_path / "settings.yaml"
    config.write_text(yaml.safe_dump(_env(service)), encoding="utf-8")
    command = ServiceProfile(service, IMAGE, "asia-southeast1", config).command()
    assert command[3] == f"lumi-mvp-{service}"
    assert "--no-allow-unauthenticated" in command
    assert command[command.index("--port") + 1] == str(port)
    assert command[command.index("--min-instances") + 1] == "0"
    assert command[command.index("--max-instances") + 1] == "1"
    assert f"lumi-mvp-{service}@lumi-mvp-se2026-20261205.iam.gserviceaccount.com" in command
    database_secret = (
        "lumi-mvp-learning-v2-database-url"
        if service == "learning"
        else f"lumi-mvp-{service}-database-url"
    )
    assert database_secret + ":latest" in " ".join(command)
    assert f"lumi-mvp-{service}-service-jwt-key:latest" in " ".join(command)
    assert ("--use-http2" in command) is (service == "document")
    if service == "document":
        assert command[command.index("--memory") + 1] == "4Gi"
        assert command[command.index("--concurrency") + 1] == "1"
        dockerfile = (Path(__file__).resolve().parents[2] / "services/document/Dockerfile").read_text()
        assert "EXPOSE 8001" in dockerfile
        assert '"--port", "8001"' in dockerfile
    if service == "ai":
        volume = command[command.index("--add-volume") + 1]
        assert "bucket=lumi-mvp-ai-artifacts" in volume
        assert "mount-options=only-dir=rag/indexes" in volume
        mount = command[command.index("--add-volume-mount") + 1]
        assert mount == "volume=ai-index,mount-path=/var/lib/lumi-ai-index"


def test_profile_rejects_mutable_images_and_missing_configuration(tmp_path):
    with pytest.raises(ValueError, match="immutable"):
        ServiceProfile("core", "image:latest", "asia-southeast1", tmp_path / "x").command()
    with pytest.raises(ValueError, match="configuration"):
        ServiceProfile("core", IMAGE, "asia-southeast1", tmp_path / "x").command()


def test_ai_profile_mounts_one_shared_openrouter_secret_for_all_model_adapters(tmp_path):
    values = _env("ai")
    openrouter_path = "/run/secrets/ai-openrouter.key"
    values.update(
        {
            "LLM_API_KEY_FILE": openrouter_path,
            "AI_EMBEDDING_EXTERNAL_API_KEY_FILE": openrouter_path,
            "AI_RERANKER_EXTERNAL_API_KEY_FILE": openrouter_path,
            "AI_OCR_EXTERNAL_API_KEY_FILE": openrouter_path,
        }
    )
    config = tmp_path / "ai.yaml"
    config.write_text(yaml.safe_dump(values), encoding="utf-8")

    command = ServiceProfile("ai", IMAGE, "asia-southeast1", config).command()
    secret_flags = command[command.index("--set-secrets") + 1]
    assert secret_flags.count("/run/secrets/ai-openrouter.key=") == 1
    assert "/run/secrets/ai-openrouter.key=lumi-mvp-ai-openrouter-key:latest" in secret_flags
    assert "lumi-mvp-ai-embedding-provider-key" not in secret_flags
    assert "lumi-mvp-ai-reranker-provider-key" not in secret_flags
