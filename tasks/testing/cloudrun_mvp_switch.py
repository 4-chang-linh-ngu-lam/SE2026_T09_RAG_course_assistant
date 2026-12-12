"""Prepare or execute bounded MVP ingress and queue controls; never delete data."""

import argparse
import json
import re
import shlex
from pathlib import Path

import yaml

from tasks.testing.gcloud_cli import run_gcloud

PROJECT = "lumi-mvp-se2026-20261205"
REGION = re.compile(r"^[a-z]+(?:-[a-z0-9]+)+[0-9]$")
QUEUE = re.compile(r"^lumi-mvp-[a-z0-9-]{1,60}$")
JOB = re.compile(r"^lumi-mvp-[a-z0-9-]{1,60}$")
ENV_UPDATE_DELIMITER = "~"
AI_RESTORE_PREFIXES = ("AI_", "LLM_", "LLAMA_")

def commands(
    state: str,
    region: str,
    queues: list[str],
    *,
    scheduler_jobs: list[str] | None = None,
    reconciliation_jobs: list[str] | None = None,
    ai_configuration: str | None = None,
) -> list[list[str]]:
    if state not in {"on", "off"} or not REGION.fullmatch(region):
        raise ValueError("Invalid MVP state or region")
    if not queues or len(set(queues)) != len(queues) or any(not QUEUE.fullmatch(q) for q in queues):
        raise ValueError("Provide unique MVP queue names")
    scheduler_jobs = scheduler_jobs or []
    reconciliation_jobs = reconciliation_jobs or []
    if any(not JOB.fullmatch(job) for job in scheduler_jobs + reconciliation_jobs):
        raise ValueError("Only lumi-mvp scheduler and reconciliation jobs are allowed")
    if len(set(scheduler_jobs)) != len(scheduler_jobs) or len(set(reconciliation_jobs)) != len(reconciliation_jobs):
        raise ValueError("Duplicate scheduler or reconciliation job")
    ingress = [
        "gcloud", "run", "services", "update", "lumi-mvp-gateway", "--project", PROJECT,
        "--region", region, "--ingress", "internal" if state == "off" else "all", "--quiet",
    ]
    queue_commands = [
        ["gcloud", "tasks", "queues", "pause" if state == "off" else "resume", q,
         "--project", PROJECT, "--location", region, "--quiet"]
        for q in queues
    ]
    scheduler_commands = [
        ["gcloud", "scheduler", "jobs", "pause" if state == "off" else "resume", job,
         "--project", PROJECT, "--location", region, "--quiet"]
        for job in scheduler_jobs
    ]
    if state == "off":
        ai_kill_switch = [
            "gcloud", "run", "services", "update", "lumi-mvp-ai", "--project", PROJECT,
            "--region", region,
            "--update-env-vars",
            "LLAMA_MODE=disabled,AI_EXTERNAL_PROVIDER_APPROVED=false,AI_EMBEDDING_BACKEND=local,AI_RERANKER_BACKEND=local,AI_OCR_BACKEND=disabled",
            "--quiet",
        ]
        ai_worker_kill_switch = [
            "gcloud", "run", "jobs", "update", "lumi-mvp-ai-worker", "--project", PROJECT,
            "--region", region,
            "--update-env-vars",
            "LLAMA_MODE=disabled,AI_EXTERNAL_PROVIDER_APPROVED=false,AI_EMBEDDING_BACKEND=local,AI_RERANKER_BACKEND=local,AI_OCR_BACKEND=disabled",
            "--quiet",
        ]
        return [ingress, *scheduler_commands, *queue_commands, ai_kill_switch, ai_worker_kill_switch]
    ai_restore = []
    if ai_configuration is not None:
        config_path = Path(ai_configuration)
        if not config_path.is_file():
            raise ValueError("AI restoration config file must exist")
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not raw:
            raise ValueError("AI restoration config must be a nonempty flat mapping")
        for name, value in raw.items():
            if not isinstance(name, str) or not isinstance(value, (str, int, float, bool)):
                raise TypeError("AI restoration config must contain scalar environment values")
            secret_variable = re.compile(
                r"(?:SECRET|PASSWORD|DATABASE_URL|PRIVATE_KEY|API_KEY|(?:ACCESS|REFRESH|AUTH|SESSION|SERVICE_JWT)_TOKEN)$",
                re.IGNORECASE,
            )
            if secret_variable.search(name) and not name.upper().endswith("_FILE"):
                raise ValueError("AI restoration config cannot contain secret payload variables")
            if isinstance(value, str) and ("sk-or-v1-" in value or "BEGIN PRIVATE KEY" in value):
                raise ValueError("AI restoration config cannot contain credential values")
            if ENV_UPDATE_DELIMITER in str(value):
                raise ValueError("AI config contains the reserved gcloud update delimiter")
        if raw.get("CLOUD_RUN_IAM_AUTH_ENABLED") not in {True, "true", "True"}:
            raise ValueError("AI restoration requires Cloud Run IAM")
        if raw.get("AI_BUDGET_LEDGER_BACKEND") != "postgres":
            raise ValueError("AI restoration requires the shared PostgreSQL budget ledger")
        if raw.get("AI_EXTERNAL_PROVIDER_APPROVED") not in {True, "true", "True"}:
            raise ValueError("AI provider approval must be true in the restoration config")
        if not any(raw.get(key) == "external" for key in (
            "AI_EMBEDDING_BACKEND", "AI_RERANKER_BACKEND", "AI_OCR_BACKEND"
        )) and raw.get("LLAMA_MODE") != "openai_compatible":
            raise ValueError("AI config does not select an explicitly approved external provider")
        restorable = {
            name: value for name, value in raw.items()
            if name.startswith(AI_RESTORE_PREFIXES)
        }
        if not restorable:
            raise ValueError("AI restoration config has no AI runtime settings")
        env_updates = f"^{ENV_UPDATE_DELIMITER}^" + ENV_UPDATE_DELIMITER.join(
            f"{name}={str(value).lower() if isinstance(value, bool) else value}"
            for name, value in sorted(restorable.items())
        )
        ai_restore = [[
            "gcloud", "run", "services", "update", "lumi-mvp-ai", "--project", PROJECT,
            "--region", region, f"--update-env-vars={env_updates}", "--quiet",
        ], [
            "gcloud", "run", "jobs", "update", "lumi-mvp-ai-worker", "--project", PROJECT,
            "--region", region, f"--update-env-vars={env_updates}", "--quiet",
        ]]
    reconcile_commands = [
        ["gcloud", "run", "jobs", "execute", job, "--project", PROJECT,
         "--region", region, "--wait", "--quiet"]
        for job in reconciliation_jobs
    ]
    return [*queue_commands, *reconcile_commands, *scheduler_commands, *ai_restore, ingress]


def cancel_active_worker_executions(region: str, jobs: list[str]) -> list[str]:
    """Cancel only unfinished MVP Job executions; durable DB rows remain for reconciliation."""
    if not REGION.fullmatch(region) or not jobs or any(not JOB.fullmatch(job) for job in jobs):
        raise ValueError("Active-execution cancellation requires MVP worker job names")
    cancelled = []
    for job in jobs:
        listing = run_gcloud(
            ["gcloud", "run", "jobs", "executions", "list", "--job", job,
             "--project", PROJECT, "--region", region, "--format=json"],
            check=True, capture_output=True, text=True, timeout=30,
        )
        executions = json.loads(listing.stdout or "[]")
        if not isinstance(executions, list):
            raise TypeError("Cloud Run returned an invalid execution list")
        for execution in executions:
            if not isinstance(execution, dict):
                raise TypeError("Cloud Run returned an invalid execution record")
            status = execution.get("status") if isinstance(execution.get("status"), dict) else {}
            if status.get("completionTime"):
                continue
            metadata = execution.get("metadata") if isinstance(execution.get("metadata"), dict) else {}
            name = metadata.get("name")
            if not isinstance(name, str) or not name:
                raise RuntimeError("Cloud Run execution identity is unavailable")
            execution_id = name.rsplit("/", 1)[-1]
            run_gcloud(
                ["gcloud", "run", "jobs", "executions", "cancel", execution_id,
                 "--project", PROJECT, "--region", region, "--quiet"],
                check=True, timeout=120,
            )
            cancelled.append(execution_id)
    return cancelled


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state", choices=("on", "off"))
    parser.add_argument("--region", required=True)
    parser.add_argument("--queue", action="append", required=True)
    parser.add_argument("--scheduler-job", action="append", default=[])
    parser.add_argument("--reconciliation-job", action="append", default=[])
    parser.add_argument("--worker-job", action="append", default=[])
    parser.add_argument("--ai-approved-config-file")
    parser.add_argument("--ai-provider-approval-verified", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--billing-quota-and-isolation-verified", action="store_true")
    args = parser.parse_args()
    planned = commands(
        args.state,
        args.region,
        args.queue,
        scheduler_jobs=args.scheduler_job,
        reconciliation_jobs=args.reconciliation_job,
        ai_configuration=args.ai_approved_config_file,
    )
    if args.apply and not args.billing_quota_and_isolation_verified:
        parser.error("Apply requires verified billing, quota and isolation gates")
    if args.apply and args.state == "on" and args.ai_approved_config_file and not args.ai_provider_approval_verified:
        parser.error("Restoring external AI requires verified provider/model/quota/budget approval")
    for command in planned:
        if args.apply:
            run_gcloud(command, check=True, timeout=120)
        else:
            print(shlex.join(command))
    if args.apply and args.state == "off" and args.worker_job:
        cancelled = cancel_active_worker_executions(args.region, args.worker_job)
        print(json.dumps({"cancelled_worker_executions": cancelled}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
