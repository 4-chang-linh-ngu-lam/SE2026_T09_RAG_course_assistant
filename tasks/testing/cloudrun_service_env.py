"""Environment-name map matching each service's actual Pydantic settings prefix."""

import json
from pathlib import Path

from tasks.testing.cloudrun_config import read_cloudrun_config
from tasks.testing.cloudrun_migration_jobs import SERVICES

_NAMES = {
    "core": ("DATABASE_URL", "SERVICE_JWT_PRIVATE_KEY_FILE", "SERVICE_JWT_TRUSTED_KEYS_JSON", "CLOUD_RUN_IAM_AUTH_ENABLED", "CORE_CLOUD_TASKS_DISPATCH_ENABLED", "CORE_CLOUD_TASKS"),
    "document": ("DOCUMENT_DATABASE_URL", "DOCUMENT_SERVICE_JWT_PRIVATE_KEY_FILE", "DOCUMENT_SERVICE_JWT_TRUSTED_KEYS_JSON", "DOCUMENT_CLOUD_RUN_IAM_AUTH_ENABLED", "DOCUMENT_CLOUD_TASKS_DISPATCH_ENABLED", "DOCUMENT_CLOUD_TASKS"),
    "learning": ("LEARNING_DATABASE_URL", "LEARNING_SERVICE_JWT_PRIVATE_KEY_FILE", "LEARNING_SERVICE_JWT_TRUSTED_KEYS_JSON", "LEARNING_CLOUD_RUN_IAM_AUTH_ENABLED", "LEARNING_CLOUD_TASKS_DISPATCH_ENABLED", "LEARNING_CLOUD_TASKS"),
    "notification": ("NOTIFICATION_DATABASE_URL", "NOTIFICATION_SERVICE_JWT_PRIVATE_KEY_FILE", "NOTIFICATION_SERVICE_JWT_TRUSTED_KEYS_JSON", "NOTIFICATION_CLOUD_RUN_IAM_AUTH_ENABLED", "NOTIFICATION_CLOUD_TASKS_DISPATCH_ENABLED", "NOTIFICATION_CLOUD_TASKS"),
    "ai": ("AI_DATABASE_URL", "SERVICE_JWT_PRIVATE_KEY_FILE", "SERVICE_JWT_TRUSTED_KEYS_JSON", "CLOUD_RUN_IAM_AUTH_ENABLED", "AI_CLOUD_TASKS_ENABLED", "AI_CLOUD_TASKS"),
}


def validate_service_environment(service: str, path: Path) -> dict:
    if service not in SERVICES:
        raise ValueError("Unsupported MVP service")
    values = read_cloudrun_config(path, require_iam=False)
    _database_variable, key_file_variable, trust_variable, iam_variable, task_variable, task_prefix = _NAMES[service]
    if values.get(iam_variable) not in {True, "true", "True"}:
        raise ValueError(f"{service} profile must enable {iam_variable}")
    if values.get(key_file_variable) != "/var/run/lumi/service-jwt.pem":
        raise ValueError(f"{service} profile must mount its application private key at the configured path")
    trust = values.get(trust_variable)
    if not isinstance(trust, str) or not trust.strip():
        raise ValueError(f"{service} profile is missing its public Service JWT trust map")
    try:
        trusted_keys = json.loads(trust)
    except json.JSONDecodeError:
        raise ValueError(f"{service} public Service JWT trust map is invalid JSON") from None
    if not isinstance(trusted_keys, dict) or not trusted_keys:
        raise ValueError(f"{service} public Service JWT trust map is empty")
    for entry in trusted_keys.values():
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("issuer"), str) or not entry["issuer"].strip()
            or not isinstance(entry.get("subject"), str) or not entry["subject"].strip()
            or not isinstance(entry.get("audiences"), list) or not entry["audiences"]
            or not isinstance(entry.get("scopes"), list) or not entry["scopes"]
            or not isinstance(entry.get("public_key_pem"), str)
            or not entry["public_key_pem"].startswith("-----BEGIN PUBLIC KEY-----")
        ):
            raise ValueError("Cloud Run trust maps must include inline public PEMs and caller restrictions")
    if values.get(task_variable) not in {True, "true", "True"}:
        raise ValueError(f"MVP Cloud Tasks wake-up configuration must enable {task_variable}")
    target_fields = ("PROJECT", "REGION", "QUEUE", "WORKER_JOB", "INVOKER_SERVICE_ACCOUNT")
    if any(not isinstance(values.get(f"{task_prefix}_{field}"), str) or not values[f"{task_prefix}_{field}"].strip() for field in target_fields):
        raise ValueError(f"{service} profile is missing a Cloud Tasks target field")
    if service == "document" and (
        values.get("DOCUMENT_STORAGE_BACKEND") != "gcs"
        or not values.get("DOCUMENT_GCS_BUCKET_NAME")
        or values.get("DOCUMENT_MALWARE_SCANNER_MODE") != "on_demand"
        or not values.get("DOCUMENT_MALWARE_SIGNATURES_BUCKET")
    ):
        raise ValueError("Cloud Run Document requires GCS storage and on-demand GCS-backed malware scanning")
    if service == "ai" and (
        values.get("AI_INDEX_STORAGE_BACKEND") != "gcs"
        or not values.get("AI_INDEX_GCS_BUCKET_NAME")
        or not isinstance(values.get("AI_INDEX_ROOT"), str)
        or not values["AI_INDEX_ROOT"].startswith("/")
        or not isinstance(values.get("AI_INDEX_GCS_PREFIX"), str)
        or not values["AI_INDEX_GCS_PREFIX"].strip("/")
        or values.get("AI_BUDGET_LEDGER_BACKEND") != "postgres"
        or values.get("AI_OCR_BACKEND") not in {"external", "disabled"}
    ):
        raise ValueError("Cloud Run AI requires GCS indexes, PostgreSQL ledger and no local OCR backend")
    return values


def database_environment_name(service: str) -> str:
    if service not in SERVICES:
        raise ValueError("Unsupported MVP service")
    return _NAMES[service][0]


def service_key_file_environment_name(service: str) -> str:
    if service not in SERVICES:
        raise ValueError("Unsupported MVP service")
    return _NAMES[service][1]
