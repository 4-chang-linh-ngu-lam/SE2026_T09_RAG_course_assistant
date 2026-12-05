"""Create empty MVP Secret Manager objects after account gates are verified."""

from __future__ import annotations

import argparse

from tasks.testing.gcloud_cli import run_gcloud

PROJECT = "lumi-mvp-se2026-20261205"
DATABASES = ("core", "document", "learning", "notification", "ai")
SECRET_NAMES = (
    *(f"lumi-mvp-{service}-database-url" for service in DATABASES),
    *(f"lumi-mvp-{service}-migration-database-url" for service in DATABASES),
    *(f"lumi-mvp-{service}-service-jwt-key" for service in DATABASES),
    "lumi-mvp-core-user-jwt-secret",
    "lumi-mvp-smtp-username",
    "lumi-mvp-smtp-password",
    "lumi-mvp-ai-llm-provider-key",
    "lumi-mvp-ai-embedding-provider-key",
    "lumi-mvp-ai-reranker-provider-key",
    "lumi-mvp-ai-ocr-provider-key",
)


def create_command(name: str) -> list[str]:
    if name not in SECRET_NAMES:
        raise ValueError("Only inventory-listed MVP secrets may be created")
    return [
        "gcloud", "secrets", "create", name, "--project", PROJECT,
        "--replication-policy", "automatic", "--quiet",
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--billing-quota-and-isolation-verified", action="store_true")
    parser.add_argument("--include-ai-provider-secrets", action="store_true")
    parser.add_argument("--ai-provider-model-budget-approved", action="store_true")
    args = parser.parse_args()
    names = SECRET_NAMES if args.include_ai_provider_secrets else SECRET_NAMES[:-4]
    if args.include_ai_provider_secrets and not args.ai_provider_model_budget_approved:
        parser.error("AI provider secret objects require exact provider/model/budget approval")
    if not args.apply:
        for name in names:
            print(" ".join(create_command(name)))
        return 0
    if not args.billing_quota_and_isolation_verified:
        parser.error("Apply requires verified billing, quota and environment isolation")
    for name in names:
        probe = run_gcloud(
            ["gcloud", "secrets", "describe", name, "--project", PROJECT, "--quiet"],
            check=False, capture_output=True, text=True, timeout=30,
        )
        if probe.returncode == 0:
            continue
        if "NOT_FOUND" not in probe.stderr and "not found" not in probe.stderr.lower():
            raise RuntimeError(f"Cannot verify existing Secret Manager object {name}; refusing to create")
        run_gcloud(create_command(name), check=True, timeout=60, capture_output=True)
    print(f"Verified {len(names)} MVP Secret Manager objects; no secret versions or payloads were created.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
