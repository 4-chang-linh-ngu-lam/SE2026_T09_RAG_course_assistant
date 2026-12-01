"""Create ephemeral per-service RS256 keys and a Testing-only Compose env file."""

from __future__ import annotations

import argparse
import json
import os
import secrets
from hashlib import sha256
from pathlib import Path
from uuid import NAMESPACE_DNS, uuid5

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

SERVICES = ("core", "document", "learning", "notification", "ai")
SERVICE_UIDS = {"core": 10001, "document": 10002, "learning": 10003, "notification": 10004, "ai": 10002}

# Exact outbound service calls in the current adapters. Trust is scoped per receiver.
CALLS: dict[str, dict[str, tuple[str, ...]]] = {
    "core": {"notification": ("notification:events:write",)},
    "document": {
        "core": ("core:auth:introspect", "core:check_access"),
        "ai": ("ai:ingestion:submit", "ai:ingestion:status"),
    },
    "learning": {
        "core": ("core:auth:introspect", "core:check_access"),
        "notification": ("notification:events:write",),
        "document": ("document:rag_scope:read", "document:rag_scope:validate"),
        "ai": (
            "ai:question-generation:submit",
            "ai:question-generation:status",
            "ai:grading:submit",
            "ai:grading:status",
            "ai:analytics:export",
        ),
    },
    "notification": {
        "core": ("core:auth:introspect", "core:notifications:resolve"),
        "learning": ("learning:notifications:resolve",),
    },
    "ai": {
        "core": ("core:auth:introspect", "core:check_access"),
        "document": (
            "document:file:read",
            "document:rag_scope:read",
            "document:rag_scope:validate",
            "document:index:rebuild",
            "document:index:rebuild:status",
        ),
        "learning": ("learning:assessment-policy:check",),
    },
}


def _key_id(service: str, public_pem: bytes) -> str:
    fingerprint = sha256(public_pem).hexdigest()[:16]
    return f"testing-{service}-{fingerprint}"


def _write_private_key(path: Path, contents: bytes, *, set_container_owner: bool) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        if set_container_owner and hasattr(os, "chown"):
            os.chown(path, SERVICE_UIDS[path.stem], -1)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def _dotenv(name: str, value: str) -> str:
    if any(character in value for character in "\r\n"):
        raise ValueError(f"Newlines are not supported in Testing setting {name}")
    if value.startswith(("[", "{")):
        return f"{name}='{value}'"
    return f"{name}={value}"


def provision(output_dir: Path, *, set_container_owner: bool = False) -> dict[str, object]:
    output_dir = output_dir.resolve()
    secrets_dir = output_dir / "secrets"
    public_dir = secrets_dir / "public"
    if (output_dir / "testing.env").exists() or secrets_dir.exists():
        raise FileExistsError("Testing configuration already exists; refusing to overwrite keys")
    public_dir.mkdir(parents=True, mode=0o750)
    os.chmod(secrets_dir, 0o750)
    os.chmod(public_dir, 0o755)

    private_paths: dict[str, Path] = {}
    key_ids: dict[str, str] = {}
    for service in SERVICES:
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        private_pem = private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        public_pem = private_key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        private_path = secrets_dir / f"{service}.key"
        public_path = public_dir / f"{service}.pem"
        _write_private_key(private_path, private_pem, set_container_owner=set_container_owner)
        public_path.write_bytes(public_pem)
        os.chmod(public_path, 0o444)
        private_paths[service] = private_path
        key_ids[service] = _key_id(service, public_pem)

    trust: dict[str, dict[str, dict[str, object]]] = {service: {} for service in SERVICES}
    for caller, recipients in CALLS.items():
        for recipient, scopes in recipients.items():
            key_id = key_ids[caller]
            trust[recipient][key_id] = {
                "issuer": f"urn:lumi:service:{caller}",
                "subject": caller,
                "public_key_file": f"/run/lumi-public-keys/{caller}.pem",
                "audiences": [recipient],
                "scopes": list(scopes),
            }

    values: dict[str, str] = {
        "LUMI_ENVIRONMENT": "testing",
        "COMPOSE_PROJECT_NAME": "lumi-testing",
        "POSTGRES_DB": "postgres",
        "POSTGRES_USER": "lumi_testing_admin",
        "POSTGRES_PASSWORD": secrets.token_hex(32),
        "CORE_DATABASE_NAME": f"test_core_{secrets.token_hex(4)}",
        "CORE_DATABASE_USER": "lumi_core",
        "CORE_DATABASE_PASSWORD": secrets.token_hex(32),
        "CORE_SEED_ADMIN_EMAIL": "admin@seed.example.com",
        "CORE_SEED_ADMIN_PASSWORD": secrets.token_urlsafe(32),
        "CORE_SEED_SCHOOL_ID": str(uuid5(NAMESPACE_DNS, "lumi-testing-school")),
        "CORE_SEED_SCHOOL_NAME": "Lumi Isolated Testing School",
        "SECRET_KEY": secrets.token_hex(48),
        "COOKIE_SECURE": "false",
        "PUBLIC_WEB_URL": "http://localhost:8080",
        "WEB_ORIGIN": "http://localhost:8080",
        "NEXT_PUBLIC_DATA_MODE": "live",
        "CORE_PORT": "8000",
        "DOCUMENT_PORT": "8100",
        "LEARNING_PORT": "8200",
        "NOTIFICATION_PORT": "8300",
        "WEB_PORT": "3000",
        "GATEWAY_PORT": "8080",
        "DOCUMENT_DATABASE_NAME": "lumi_document",
        "DOCUMENT_DATABASE_USER": "lumi_document",
        "DOCUMENT_DATABASE_PASSWORD": secrets.token_hex(32),
        "DOCUMENT_ENVIRONMENT": "testing",
        "DOCUMENT_AI_MODE": "http",
        "DOCUMENT_AI_API_URL": "http://ai:8001",
        "DOCUMENT_INTERNAL_URL": "http://document:8100",
        "DOCUMENT_CORE_API_URL": "http://core:8000",
        "DOCUMENT_CORE_AUTHORIZATION_TIMEOUT_SECONDS": "3",
        "DOCUMENT_ALLOW_LOCAL_DATABASE_PROVISIONING": "true",
        "DOCUMENT_DATABASE_ADMIN_URL": "postgresql+psycopg://lumi_testing_admin:${POSTGRES_PASSWORD}@db:5432/postgres",
        "LEARNING_DATABASE_NAME": "lumi_learning",
        "LEARNING_DATABASE_USER": "lumi_learning",
        "LEARNING_DATABASE_PASSWORD": secrets.token_hex(32),
        "LEARNING_ENVIRONMENT": "testing",
        "LEARNING_AI_MODE": "http",
        "LEARNING_AI_API_URL": "http://ai:8001",
        "LEARNING_DOCUMENT_API_URL": "http://document:8100",
        "LEARNING_ALLOW_LOCAL_DATABASE_PROVISIONING": "true",
        "LEARNING_DATABASE_ADMIN_URL": "postgresql+psycopg://lumi_testing_admin:${POSTGRES_PASSWORD}@db:5432/postgres",
        "NOTIFICATION_DATABASE_NAME": "lumi_notification",
        "NOTIFICATION_DATABASE_USER": "lumi_notification",
        "NOTIFICATION_DATABASE_PASSWORD": secrets.token_hex(32),
        "NOTIFICATION_ENVIRONMENT": "testing",
        "NOTIFICATION_ALLOW_LOCAL_DATABASE_PROVISIONING": "true",
        "NOTIFICATION_DATABASE_ADMIN_URL": "postgresql+psycopg://lumi_testing_admin:${POSTGRES_PASSWORD}@db:5432/postgres",
        "NOTIFICATION_API_URL": "http://notification:8300",
        "AI_DATABASE_NAME": "lumi_ai",
        "AI_DATABASE_USER": "lumi_ai",
        "AI_DATABASE_PASSWORD": secrets.token_hex(32),
        "AI_DATABASE_URL": "",
        "CORE_API_URL": "http://core:8000",
        "AI_INDEX_ROOT": "/var/lib/lumi-ai-index",
        "DOCUMENT_MODE": "http",
        "DOCUMENT_API_URL": "http://document:8100",
        "LEARNING_MODE": "http",
        "LEARNING_API_URL": "http://learning:8200",
        "LLAMA_MODE": "openai_compatible",
        "LLM_API_BASE": "https://openrouter.ai/api/v1",
        "LLM_API_KEY_FILE": "/run/secrets/openrouter.key",
        "LLM_MODEL": "openai/gpt-5.5",
        "LLM_OPENROUTER_PROVIDER": "openai/flex",
        "LLM_OPENROUTER_MAX_PROMPT_PRICE": "2.50",
        "LLM_OPENROUTER_MAX_COMPLETION_PRICE": "15.00",
        "LLM_CONTEXT_TOKENS": "16384",
        "LLAMA_OUTPUT_CEILING": "768",
        "LLAMA_TIMEOUT_SECONDS": "60",
        "AI_LLM_SLOTS": "1",
        "AI_OPENROUTER_BUDGET_USD": "2.50",
        "AI_OPENROUTER_BUDGET_PATH": "/var/lib/lumi-ai-index/openrouter-budget/budget.sqlite3",
        "AI_OPENROUTER_MAX_CONCURRENT_REQUESTS": "1",
        "AI_OPENROUTER_MAX_REQUESTS_PER_MINUTE": "1",
    }
    values["AI_DATABASE_URL"] = (
        f"postgresql+psycopg://lumi_ai:{values['AI_DATABASE_PASSWORD']}@db:5432/lumi_ai"
    )
    values["DATABASE_URL"] = (
        f"postgresql+psycopg://lumi_core:{values['CORE_DATABASE_PASSWORD']}"
        f"@db:5432/{values['CORE_DATABASE_NAME']}"
    )
    for service in SERVICES:
        prefix = "AI_" if service == "ai" else f"{service.upper()}_"
        audiences = sorted(CALLS[service])
        scopes = sorted({scope for target in CALLS[service].values() for scope in target})
        values.update(
            {
                f"{prefix}SERVICE_JWT_IDENTITY": service,
                f"{prefix}SERVICE_JWT_ISSUER": f"urn:lumi:service:{service}",
                f"{prefix}SERVICE_JWT_KEY_ID": key_ids[service],
                f"{prefix}SERVICE_JWT_PRIVATE_KEY_FILE": "/run/lumi-service-private.pem",
                f"{prefix}SERVICE_JWT_TRUSTED_KEYS_JSON": json.dumps(
                    trust[service], separators=(",", ":"), sort_keys=True
                ),
                f"{prefix}SERVICE_JWT_EXPECTED_AUDIENCE": service,
                f"{prefix}SERVICE_JWT_ISSUED_AUDIENCES": json.dumps(audiences),
                f"{prefix}SERVICE_JWT_ISSUED_SCOPES": json.dumps(scopes),
                f"{prefix}SERVICE_JWT_TTL_SECONDS": "300",
                f"{prefix}SERVICE_JWT_CLOCK_SKEW_SECONDS": "30",
            }
        )

    env_path = output_dir / "testing.env"
    output_dir.mkdir(parents=True, exist_ok=True)
    env_path.write_text(
        "\n".join(_dotenv(name, value) for name, value in sorted(values.items())) + "\n",
        encoding="utf-8",
    )
    os.chmod(env_path, 0o600)
    return {
        "env_file": str(env_path),
        "service_key_ids": key_ids,
        "private_key_files": {name: str(path) for name, path in private_paths.items()},
        "public_key_directory": str(public_dir),
        "trusted_call_edges": sum(len(targets) for targets in CALLS.values()),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument(
        "--container-owner",
        action="store_true",
        help="Assign private keys to the non-root UIDs used by the Compose service images",
    )
    args = parser.parse_args()
    if args.container_owner and (os.name != "posix" or os.geteuid() != 0):
        parser.error("--container-owner requires root on the Linux Testing host")
    print(json.dumps(provision(args.output_dir, set_container_owner=args.container_owner), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
