"""Create secret-free Cloud Run environment files from generated signer metadata.

The source Testing env contains credentials. This script reads it but only copies
the public Service JWT trust maps and identity metadata into Cloud Run configs.
Database URLs, private keys, user JWT keys, passwords and provider keys are never
copied to the output. The user supplies service origins after the first deploy.
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from tasks.testing.cloudrun_config import read_cloudrun_config
from tasks.testing.cloudrun_migration_jobs import PROJECT, SERVICES

_SERVICE_PREFIX = {"core": "", "document": "DOCUMENT_", "learning": "LEARNING_", "notification": "NOTIFICATION_", "ai": ""}
_SOURCE_PREFIX = {"core": "CORE_", "document": "DOCUMENT_", "learning": "LEARNING_", "notification": "NOTIFICATION_", "ai": "AI_"}
_SERVICE_URL = re.compile(r"^https://(?:[a-z0-9-]+\.)+run\.app/?$")
_SERVICE_FIELDS = (
    "IDENTITY", "ISSUER", "KEY_ID", "TRUSTED_KEYS_JSON", "EXPECTED_AUDIENCE",
    "ISSUED_AUDIENCES", "ISSUED_SCOPES", "TTL_SECONDS", "CLOCK_SKEW_SECONDS",
)


def read_generated_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if not line or line.lstrip().startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if value.startswith("'") and value.endswith("'"):
            value = value[1:-1]
        values[name] = value
    return values


def load_service_origins(path: Path) -> dict[str, str]:
    origins = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(origins, dict) or set(origins) != set(SERVICES):
        raise ValueError("Origin JSON must map exactly core/document/learning/notification/ai")
    for service, value in origins.items():
        if not isinstance(value, str) or not _SERVICE_URL.fullmatch(value):
            raise ValueError(f"{service} origin must be a Cloud Run HTTPS origin")
        parsed = urlsplit(value)
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError(f"{service} origin cannot contain credentials or URL parameters")
        origins[service] = value.rstrip("/")
    return origins


def _task_env(service: str, region: str) -> dict[str, str]:
    prefix = {"core": "CORE_CLOUD_TASKS", "document": "DOCUMENT_CLOUD_TASKS", "learning": "LEARNING_CLOUD_TASKS", "notification": "NOTIFICATION_CLOUD_TASKS", "ai": "AI_CLOUD_TASKS"}[service]
    enabled = {"core": "CORE_CLOUD_TASKS_DISPATCH_ENABLED", "document": "DOCUMENT_CLOUD_TASKS_DISPATCH_ENABLED", "learning": "LEARNING_CLOUD_TASKS_DISPATCH_ENABLED", "notification": "NOTIFICATION_CLOUD_TASKS_DISPATCH_ENABLED", "ai": "AI_CLOUD_TASKS_ENABLED"}[service]
    return {
        enabled: "true",
        f"{prefix}_PROJECT": PROJECT,
        f"{prefix}_REGION": region,
        f"{prefix}_QUEUE": f"lumi-mvp-{service}-tasks",
        f"{prefix}_WORKER_JOB": f"lumi-mvp-{service}-worker",
        f"{prefix}_INVOKER_SERVICE_ACCOUNT": f"lumi-mvp-{service}@{PROJECT}.iam.gserviceaccount.com",
    }


def render_environment_files(
    *, generated_env: Path, service_origins: Path, web_origin: str, region: str,
    document_bucket: str, ai_bucket: str, clamav_bucket: str, output_dir: Path,
    smtp_config: Path | None = None,
) -> list[Path]:
    source = read_generated_dotenv(generated_env)
    origins = load_service_origins(service_origins)
    web = urlsplit(web_origin)
    if web.scheme != "https" or not web.hostname or web.username or web.password or web.path not in {"", "/"} or web.query or web.fragment:
        raise ValueError("WEB_ORIGIN must be a credential-free HTTPS origin")
    if not re.fullmatch(r"[a-z]+(?:-[a-z0-9]+)+[0-9]", region):
        raise ValueError("Invalid Cloud Run region")
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    service_envs: dict[str, dict[str, object]] = {}
    for service in SERVICES:
        source_prefix = _SOURCE_PREFIX[service]
        target_prefix = _SERVICE_PREFIX[service]
        trust_json = source[f"{source_prefix}SERVICE_JWT_TRUSTED_KEYS_JSON"]
        trust = json.loads(trust_json)
        if not isinstance(trust, dict) or not trust or any(
            not isinstance(entry, dict)
            or not isinstance(entry.get("public_key_pem"), str)
            or "public_key_file" in entry
            for entry in trust.values()
        ):
            raise ValueError("Cloud Run trust configuration requires generated inline public_key_pem entries")
        values: dict[str, object] = {
            f"{target_prefix}SERVICE_JWT_{field}": source[f"{source_prefix}SERVICE_JWT_{field}"]
            for field in _SERVICE_FIELDS
        }
        values[f"{target_prefix}SERVICE_JWT_TRUSTED_KEYS_JSON"] = trust_json
        values[f"{target_prefix}SERVICE_JWT_PRIVATE_KEY_FILE"] = "/var/run/lumi/service-jwt.pem"
        values["CLOUD_RUN_IAM_AUTH_ENABLED" if service in {"core", "ai"} else f"{target_prefix}CLOUD_RUN_IAM_AUTH_ENABLED"] = "true"
        values.update(_task_env(service, region))
        service_envs[service] = values

    web_origin_value = f"https://{web.netloc}"
    service_envs["core"].update({
        "PUBLIC_WEB_URL": web_origin_value, "WEB_ORIGIN": web_origin_value,
        "CORS_ORIGINS": json.dumps([web_origin_value], separators=(",", ":")),
        "NOTIFICATION_API_URL": origins["notification"],
        "COOKIE_SECURE": "true",
    })
    if smtp_config is not None:
        smtp_values = read_cloudrun_config(smtp_config, require_iam=False)
        required_smtp = {"SMTP_HOST", "SMTP_PORT", "SMTP_FROM", "SMTP_SECURITY"}
        allowed_smtp = required_smtp | {"SMTP_TIMEOUT_SECONDS"}
        if not required_smtp <= set(smtp_values) or set(smtp_values) - allowed_smtp:
            raise ValueError("SMTP config requires host, port, from address and transport security")
        try:
            smtp_port = int(smtp_values["SMTP_PORT"])
        except (TypeError, ValueError):
            raise ValueError("SMTP_PORT must be an integer in 1..65535") from None
        if not 1 <= smtp_port <= 65535 or smtp_values["SMTP_SECURITY"] not in {"tls", "starttls"}:
            raise ValueError("SMTP port or transport security is invalid")
        smtp_values["SMTP_PORT"] = str(smtp_port)
        service_envs["core"].update(smtp_values)
    service_envs["document"].update({
        "DOCUMENT_ENVIRONMENT": "production", "DOCUMENT_STORAGE_BACKEND": "gcs",
        "DOCUMENT_GCS_BUCKET_NAME": document_bucket, "DOCUMENT_GCS_PREFIX": "documents",
        "DOCUMENT_CLOUD_RUN_IAM_AUTH_ENABLED": "true",
        "DOCUMENT_CORE_API_URL": origins["core"], "DOCUMENT_AI_MODE": "http",
        "DOCUMENT_CORE_AUTHORIZATION_TIMEOUT_SECONDS": source[
            "DOCUMENT_CORE_AUTHORIZATION_TIMEOUT_SECONDS"
        ],
        "DOCUMENT_AI_API_URL": origins["ai"], "DOCUMENT_INTERNAL_URL": origins["document"],
        "DOCUMENT_MALWARE_SCANNER_MODE": "on_demand",
        "DOCUMENT_MALWARE_SCANNER_SIGNATURES": "/var/lib/clamav",
        "DOCUMENT_MALWARE_SIGNATURES_BUCKET": clamav_bucket,
        "DOCUMENT_MALWARE_SIGNATURES_PREFIX": "clamav/signatures",
        "DOCUMENT_MALWARE_SIGNATURES_MAX_AGE_SECONDS": "259200",
    })
    service_envs["learning"].update({
        "LEARNING_ENVIRONMENT": "service", "LEARNING_AI_MODE": "http",
        "LEARNING_CORE_API_URL": origins["core"], "LEARNING_NOTIFICATION_API_URL": origins["notification"],
        "LEARNING_DOCUMENT_API_URL": origins["document"], "LEARNING_AI_API_URL": origins["ai"],
        "LEARNING_CLOUD_RUN_IAM_AUTH_ENABLED": "true",
    })
    service_envs["notification"].update({
        "NOTIFICATION_ENVIRONMENT": "production", "NOTIFICATION_CORE_API_URL": origins["core"],
        "NOTIFICATION_LEARNING_API_URL": origins["learning"],
        "NOTIFICATION_CLOUD_RUN_IAM_AUTH_ENABLED": "true",
    })
    service_envs["ai"].update({
        "LUMI_ENVIRONMENT": "production", "AI_ENVIRONMENT": "service",
        "AI_CORS_ORIGINS": json.dumps([web_origin_value], separators=(",", ":")),
        "AI_INDEX_ROOT": "/var/lib/lumi-ai-index", "AI_INDEX_STORAGE_BACKEND": "gcs",
        "AI_INDEX_GCS_BUCKET_NAME": ai_bucket, "AI_INDEX_GCS_PREFIX": "rag/indexes",
        "AI_BUDGET_LEDGER_BACKEND": "postgres", "CLOUD_RUN_IAM_AUTH_ENABLED": "true",
        "CORE_API_URL": origins["core"], "DOCUMENT_MODE": "http",
        "DOCUMENT_API_URL": origins["document"], "LEARNING_MODE": "http",
        "LEARNING_API_URL": origins["learning"], "LLAMA_MODE": "disabled",
        "AI_OCR_BACKEND": "disabled",
        "AI_OCR_EXTERNAL_ENDPOINT": "https://openrouter.ai/api/v1/chat/completions",
        "AI_OCR_EXTERNAL_API_KEY_FILE": "/run/secrets/ai-openrouter.key",
        "AI_OCR_EXTERNAL_MODEL": "mistralai/mistral-small-3.2-24b-instruct",
        "AI_OCR_EXTERNAL_PROVIDER": "openrouter",
        "AI_OCR_EXTERNAL_OPENROUTER_PROVIDER": "DeepInfra",
        "AI_OCR_EXTERNAL_LANGUAGES": json.dumps(["vie", "eng"], separators=(",", ":")),
        "AI_OCR_EXTERNAL_MAX_IMAGE_BYTES": "20000000",
        "AI_OCR_EXTERNAL_MAX_PROMPT_TOKENS": "4000",
        "AI_OCR_EXTERNAL_MAX_COMPLETION_TOKENS": "2000",
        "AI_OCR_EXTERNAL_PROMPT_PRICE_PER_MILLION": "0.075",
        "AI_OCR_EXTERNAL_COMPLETION_PRICE_PER_MILLION": "0.20",
    })
    gateway_env = {
        "CORE_API_URL": origins["core"], "DOCUMENT_API_URL": origins["document"],
        "LEARNING_API_URL": origins["learning"], "NOTIFICATION_API_URL": origins["notification"],
        "AI_API_URL": origins["ai"], "WEB_ORIGIN": web_origin_value,
        "CLOUD_RUN_IAM_AUTH_ENABLED": "true", "NEXT_PUBLIC_DATA_MODE": "live",
        "NEXT_PUBLIC_LEARNING_AI_SHORT_ESSAY_ENABLED": "false",
    }
    outputs = {}
    for service, values in service_envs.items():
        if "DATABASE_URL" in values or any("PASSWORD" in key or "SECRET" in key for key in values):
            raise ValueError("Generated service environment unexpectedly contains a credential field")
        outputs[service] = values
    outputs["gateway"] = gateway_env
    paths = []
    for name, values in outputs.items():
        target = output_dir / f"{name}.yaml"
        if target.exists():
            raise FileExistsError(f"Refusing to overwrite existing environment file: {target.name}")
        target.write_text(yaml.safe_dump(values, sort_keys=True), encoding="utf-8")
        paths.append(target)
    return paths


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generated-env", type=Path, required=True)
    parser.add_argument("--service-origins", type=Path, required=True)
    parser.add_argument("--web-origin", required=True)
    parser.add_argument("--region", required=True)
    parser.add_argument("--document-bucket", required=True)
    parser.add_argument("--ai-bucket", required=True)
    parser.add_argument("--clamav-bucket", required=True)
    parser.add_argument("--smtp-config", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    paths = render_environment_files(
        generated_env=args.generated_env, service_origins=args.service_origins,
        web_origin=args.web_origin, region=args.region, document_bucket=args.document_bucket,
        ai_bucket=args.ai_bucket, clamav_bucket=args.clamav_bucket, output_dir=args.output_dir,
        smtp_config=args.smtp_config,
    )
    for path in paths:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
