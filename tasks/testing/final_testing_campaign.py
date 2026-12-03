"""Run the isolated Phase 5 Testing campaign in bounded, resumable stages."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import time
import venv
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
TESTING_DIR = ROOT / ".testing"
ENV_FILE = TESTING_DIR / "testing.env"
ACCEPTANCE_ENV = TESTING_DIR / "acceptance.env"
EVIDENCE = TESTING_DIR / "artifacts" / "final-testing-campaign.json"
PG_TEST_STAGES = {"core_segmented_postgres", "document_tests_postgres", "ai_postgres"}
REQUIRED_PG16_KEYS = (
    "TEST_DATABASE_URL",
    "DOCUMENT_TEST_DATABASE_URL",
    "CORE_TEST_DATABASE_URL",
    "UNRELATED_TEST_DATABASE_URL",
    "AI_TEST_DATABASE_URL",
)
REQUIRED_ENV_KEYS = (
    *REQUIRED_PG16_KEYS,
    "DOCUMENT_DATABASE_URL",
    "DOCUMENT_DATABASE_ADMIN_URL",
    "DOCUMENT_TEST_DATABASE_DISPOSABLE",
    "DOCUMENT_ALLOW_DESTRUCTIVE_TESTS",
    "DOCUMENT_TEST_ALLOWED_HOSTS",
)
PG16_CONNECTION_KEYS = tuple(
    name for name in REQUIRED_ENV_KEYS if name != "UNRELATED_TEST_DATABASE_URL"
)


def _candidate_sha() -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True,
        timeout=5, check=True,
    )
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=ROOT, capture_output=True,
        text=True, timeout=5, check=True,
    )
    if status.stdout.strip():
        raise RuntimeError("Final campaign requires a clean checkout so evidence binds to an exact commit")
    return result.stdout.strip()


def _read_env(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.lstrip().startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def _validate_host() -> dict[str, Any]:
    if platform.system() != "Linux" or sys.version_info < (3, 12):
        raise RuntimeError("Final campaign requires the isolated Ubuntu Testing host and Python 3.12+")
    if not _is_root():
        raise RuntimeError("Final campaign requires root on the isolated Testing host")
    if not _private_file(ENV_FILE):
        raise RuntimeError("Testing env file is missing or not protected with mode 0600")
    if not _private_file(ACCEPTANCE_ENV):
        raise RuntimeError("Create protected .testing/acceptance.env with isolated test database URLs (mode 0600)")
    acceptance = _read_env(ACCEPTANCE_ENV)
    missing = sorted(set(REQUIRED_ENV_KEYS) - acceptance.keys())
    if missing:
        raise RuntimeError("Acceptance env is missing isolated PostgreSQL test URL variables: " + ", ".join(missing))
    if acceptance.get("DOCUMENT_TEST_DATABASE_DISPOSABLE", "").lower() != "true":
        raise RuntimeError("Document destructive integration tests require DOCUMENT_TEST_DATABASE_DISPOSABLE=true")
    if acceptance.get("DOCUMENT_ALLOW_DESTRUCTIVE_TESTS", "").lower() != "true":
        raise RuntimeError("Document integration requires explicit destructive-test opt-in on its isolated DB")
    allowed_hosts = {host.strip().lower() for host in acceptance.get("DOCUMENT_TEST_ALLOWED_HOSTS", "").split(",") if host.strip()}
    if not allowed_hosts:
        raise RuntimeError("DOCUMENT_TEST_ALLOWED_HOSTS must name the isolated PostgreSQL host")
    parsed_urls = {}
    for name in REQUIRED_PG16_KEYS:
        parsed = urlsplit(acceptance[name])
        if (
            parsed.scheme not in {"postgres", "postgresql", "postgresql+psycopg"}
            or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            or parsed.hostname.lower() not in allowed_hosts
        ):
            raise RuntimeError(f"{name} must target the explicitly allowed loopback PostgreSQL host")
        parsed_urls[name] = parsed
    core_test = parsed_urls["TEST_DATABASE_URL"]
    if not re.fullmatch(r"lumi_test_[a-z0-9_]+", core_test.path.lstrip("/")):
        raise RuntimeError("TEST_DATABASE_URL must target a dedicated lumi_test_* database")
    ai_test = parsed_urls["AI_TEST_DATABASE_URL"]
    if not re.fullmatch(r"lumi_test_[a-z0-9_]+", ai_test.path.lstrip("/")):
        raise RuntimeError("AI_TEST_DATABASE_URL must target a dedicated lumi_test_* database")
    document_test = parsed_urls["DOCUMENT_TEST_DATABASE_URL"]
    document_name = document_test.path.lstrip("/")
    document_role = document_test.username or ""
    if not document_name.startswith("test_document_") or document_role != "lumi_document_test_" + document_name.removeprefix("test_document_"):
        raise RuntimeError("DOCUMENT_TEST_DATABASE_URL must use its dedicated test_document_* database and owner role")
    core_neighbor = parsed_urls["CORE_TEST_DATABASE_URL"]
    if not core_neighbor.path.lstrip("/").startswith("test_core_") or not (core_neighbor.username or "").startswith("core_ci_") or core_neighbor.path == document_test.path:
        raise RuntimeError("CORE_TEST_DATABASE_URL must identify the separate test_core_* database")
    unrelated = parsed_urls["UNRELATED_TEST_DATABASE_URL"]
    if unrelated.path != document_test.path or not (unrelated.username or "").startswith("unrelated_document_test_"):
        raise RuntimeError("UNRELATED_TEST_DATABASE_URL must use a distinct role on the Document test database")
    document_app = urlsplit(acceptance["DOCUMENT_DATABASE_URL"])
    if (
        document_app.scheme != document_test.scheme
        or document_app.hostname != document_test.hostname
        or (document_app.port or 5432) != (document_test.port or 5432)
        or document_app.path != document_test.path
        or document_app.username != document_test.username
        or document_app.password != document_test.password
    ):
        raise RuntimeError("DOCUMENT_DATABASE_URL must exactly match the validated disposable Document test URL")
    document_admin = urlsplit(acceptance["DOCUMENT_DATABASE_ADMIN_URL"])
    if (
        document_admin.scheme not in {"postgres", "postgresql", "postgresql+psycopg"}
        or document_admin.hostname not in {"127.0.0.1", "localhost", "::1"}
        or document_admin.hostname.lower() not in allowed_hosts
        or document_admin.path.lstrip("/") != "postgres"
    ):
        raise RuntimeError("DOCUMENT_DATABASE_ADMIN_URL must target the local Testing PostgreSQL maintenance database")
    return {
        "python": platform.python_version(),
        "cpu_count": os.cpu_count(),
        "memory_available_gib": round(_available_memory_gib(), 2),
        "acceptance_database_urls": "configured (values withheld)",
    }


def _is_root() -> bool:
    geteuid = getattr(os, "geteuid", None)
    return geteuid is not None and geteuid() == 0


def _private_file(path: Path) -> bool:
    return path.is_file() and path.stat().st_mode & 0o777 == 0o600


def _available_memory_gib() -> float:
    for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) / 1024**2
    raise RuntimeError("Cannot read available memory")


def _verify_postgresql_16() -> dict[str, Any]:
    import psycopg

    values = _read_env(ACCEPTANCE_ENV)
    versions = {}
    for name in PG16_CONNECTION_KEYS:
        if not name.endswith("DATABASE_URL"):
            continue
        url = values[name].replace("postgresql+psycopg://", "postgresql://", 1)
        with psycopg.connect(url, connect_timeout=8) as connection:
            version, database = connection.execute(
                "SELECT current_setting('server_version_num')::integer, current_database()"
            ).fetchone()
        if version // 10000 != 16:
            raise RuntimeError(f"{name} is PostgreSQL {version // 10000}; acceptance requires PostgreSQL 16")
        versions[name] = {"major": 16, "database": database}
    return versions


def _stage(name: str, command: list[str], timeout: int, *, env: dict[str, str], cwd: Path = ROOT) -> dict[str, Any]:
    started = time.monotonic()
    try:
        result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return {"stage": name, "status": "TIMEOUT", "timeout_seconds": timeout, "elapsed_seconds": round(time.monotonic() - started, 2)}
    output = result.stdout.decode("utf-8", errors="replace") + result.stderr.decode("utf-8", errors="replace")
    skipped = sum(int(value) for value in re.findall(r"\b(\d+) skipped\b", output))
    nonpass_records = []
    record_statuses = []
    structured_skipped = 0
    for line in output.splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict):
            if type(record.get("skipped")) is int:
                structured_skipped += record["skipped"]
            if record.get("status") in {"PASS", "FAIL", "BLOCKED", "NOT_RUN", "PARTIAL", "TIMEOUT"}:
                record_statuses.append(str(record["status"]))
            if record.get("status") in {"BLOCKED", "NOT_RUN", "PARTIAL", "FAIL", "TIMEOUT"}:
                nonpass_records.append(str(record.get("status")))
    skipped += structured_skipped
    has_blocked = any(item in {"BLOCKED", "NOT_RUN", "PARTIAL"} for item in nonpass_records)
    has_failed = any(item in {"FAIL", "TIMEOUT"} for item in nonpass_records)
    if has_failed or (result.returncode != 0 and not has_blocked):
        status = "FAIL"
    elif has_blocked and (any(item == "PASS" for item in record_statuses) or skipped):
        status = "PARTIAL"
    elif has_blocked:
        status = "BLOCKED"
    elif skipped:
        status = "PARTIAL"
    else:
        status = "PASS" if result.returncode == 0 else "FAIL"
    return {
        "stage": name,
        "status": status,
        "exit_code": result.returncode,
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "skipped": skipped,
        "nonpass_records": nonpass_records,
    }


def _stage_environment(
    name: str, stack_environment: dict[str, str], acceptance_environment: dict[str, str]
) -> dict[str, str]:
    return acceptance_environment if name in PG_TEST_STAGES else stack_environment


def _redacted_environment(path: Path) -> dict[str, str]:
    output = {}
    for name, value in _read_env(path).items():
        upper = name.upper()
        if any(secret in upper for secret in ("PASSWORD", "TOKEN", "SECRET", "API_KEY")):
            continue
        if "PRIVATE_KEY" in upper and not upper.endswith("_PRIVATE_KEY_FILE"):
            continue
        if "URL" in name.upper():
            parsed = urlsplit(value)
            username = f"{parsed.username}@" if parsed.username else ""
            value = f"{parsed.scheme}://{username}{parsed.hostname or ''}:{parsed.port or ''}{parsed.path}"
        output[name] = value
    return output


def _fixture_payload(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"invalid": True}
    def redact(item: Any) -> Any:
        if isinstance(item, dict):
            return {
                key: redact(child)
                for key, child in item.items()
                if key.casefold() not in {"password", "email", "username", "access_token", "api_key"}
            }
        if isinstance(item, list):
            return [redact(child) for child in item]
        return item
    return redact(value)


def _environment_fingerprint(*, ramp_seconds: int, skip_load: bool) -> str:
    identity = {
        "testing": _redacted_environment(ENV_FILE),
        "acceptance": _redacted_environment(ACCEPTANCE_ENV),
        "campaign_mode": "controlled-ai-system-capacity-with-openrouter-disabled",
        "ramp_seconds": ramp_seconds,
        "skip_load": skip_load,
    }
    return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _fixture_fingerprint() -> str:
    identity = {
        name: _fixture_payload(TESTING_DIR / relative)
        for name, relative in (
            ("core", "fixtures/core-manifest.json"),
            ("system", "fixtures/system-manifest.json"),
            ("load", "load-fixture.json"),
        )
    }
    return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _load_evidence(candidate: str, environment_fingerprint: str) -> dict[str, Any]:
    try:
        evidence = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"candidate_sha": candidate, "stages": []}
    if (
        evidence.get("candidate_sha") != candidate
        or evidence.get("environment_fingerprint") != environment_fingerprint
    ):
        return {"candidate_sha": candidate, "stages": []}
    return evidence


def run(*, resume: bool, skip_load: bool, ramp_seconds: int = 600) -> int:
    candidate = _candidate_sha()
    environment_fingerprint = _environment_fingerprint(ramp_seconds=ramp_seconds, skip_load=skip_load)
    resources = _validate_host()
    test_env_dir = TESTING_DIR / "provision-venv"
    test_env_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not (test_env_dir / "bin/python").is_file():
        venv.EnvBuilder(with_pip=True).create(test_env_dir)
    test_python = str(test_env_dir / "bin/python")
    evidence = (
        _load_evidence(candidate, environment_fingerprint)
        if resume
        else {"candidate_sha": candidate, "stages": []}
    )
    rerun_each_time = {
        "compose_bootstrap_and_fixtures",
        "verify_postgresql_16",
        "cross_service_e2e",
        "backup_restore",
        "system_capacity_358_ccu",
        "recovery_fault_injection",
        "stop_testing_stack_preserve_volumes",
        "remove_completed_testing_volumes",
    }
    completed = {
        item["stage"]: item
        for item in evidence["stages"]
        if item.get("status") == "PASS" and item["stage"] not in rerun_each_time
    }
    verified_pg16 = False
    stack_environment = os.environ.copy()
    stack_environment.update(_read_env(ENV_FILE))
    acceptance_environment = stack_environment.copy()
    acceptance_environment.update(_read_env(ACCEPTANCE_ENV))
    stages = [
        ("compose_bootstrap_and_fixtures", [sys.executable, "-m", "tasks.testing.bootstrap_testing", "--controlled-ai"], 3600, ROOT),
        ("install_test_dependencies", [test_python, "-m", "pip", "install", "--disable-pip-version-check", "-r", str(ROOT / "services/rag/requirements-test.txt"), "-e", str(ROOT / "packages/service-auth"), "-e", str(ROOT / "services/core") + "[dev]", "-e", str(ROOT / "services/document") + "[dev]", "-e", str(ROOT / "services/notification") + "[dev]", "-e", str(ROOT / "services/ai") + "[dev]", "-e", str(ROOT / "services/learning") + "[dev]"], 1200, ROOT),
        ("rag_full_suite", [test_python, "-m", "pytest", "-c", str(ROOT / "services/rag/pytest.ini"), str(ROOT / "services/rag/tests"), "-q", "-p", "no:cacheprovider"], 1800, ROOT),
        ("verify_postgresql_16", [test_python, str(ROOT / "tasks/testing/final_testing_campaign.py"), "--verify-postgresql-16"], 120, ROOT),
        ("core_segmented_postgres", [test_python, str(ROOT / "tasks/testing/run_core_segmented.py"), "--max-rss-gib", "12"], 7200, ROOT),
        ("document_tests_postgres", [test_python, "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider"], 3600, ROOT / "services/document"),
        ("ai_postgres", [test_python, "-m", "pytest", "tests/test_postgres.py", "-q", "-p", "no:cacheprovider"], 2400, ROOT / "services/ai"),
        ("notification_suite", [test_python, "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider"], 900, ROOT / "services/notification"),
        ("learning_suite", [test_python, "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider"], 1800, ROOT / "services/learning"),
        ("cross_service_e2e", [test_python, str(ROOT / "tasks/testing/e2e_smoke.py"), "--env-file", str(ENV_FILE)], 900, ROOT),
        ("backup_restore", [test_python, str(ROOT / "tasks/testing/backup_restore.py")], 1800, ROOT),
    ]
    if not skip_load:
        stages.append(("system_capacity_358_ccu", [test_python, str(ROOT / "tasks/testing/load_test.py"), "--config", str(TESTING_DIR / "load-fixture.json"), "--profile", "system-capacity", "--users", "358", "--ramp-seconds", str(ramp_seconds)], 5400, ROOT))
    stages.append(("recovery_fault_injection", [test_python, str(ROOT / "tasks/testing/fault_injection.py")], 2400, ROOT))
    stages.append(("stop_testing_stack_preserve_volumes", [sys.executable, "-m", "tasks.testing.bootstrap_testing", "--cleanup"], 120, ROOT))
    evidence["host"] = resources
    evidence["environment_fingerprint"] = environment_fingerprint
    failure_seen = False
    for name, command, timeout, workdir in stages:
        cached = completed.get(name)
        if cached is not None and cached.get("fixture_fingerprint") == _fixture_fingerprint():
            print(json.dumps({"stage": name, "status": "RESUMED_PASS"}, sort_keys=True), flush=True)
            if name == "verify_postgresql_16":
                verified_pg16 = True
            continue
        if name in {"core_segmented_postgres", "document_tests_postgres", "ai_postgres"} and not verified_pg16:
            record = {
                "stage": name,
                "status": "BLOCKED",
                "reason": "PostgreSQL 16 server versions were not verified",
                "fixture_fingerprint": _fixture_fingerprint(),
            }
            evidence["stages"].append(record)
            print(json.dumps(record, sort_keys=True), flush=True)
            EVIDENCE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            temporary = EVIDENCE.with_suffix(".tmp")
            temporary.write_text(json.dumps(evidence, sort_keys=True, indent=2) + "\n", encoding="utf-8")
            os.chmod(temporary, 0o600)
            temporary.replace(EVIDENCE)
            failure_seen = True
            continue
        record = _stage(
            name,
            command,
            timeout,
            env=_stage_environment(name, stack_environment, acceptance_environment),
            cwd=workdir,
        )
        record["fixture_fingerprint"] = _fixture_fingerprint()
        if name == "verify_postgresql_16" and record["status"] == "PASS":
            verified_pg16 = True
            record["database_versions"] = {name: 16 for name in PG16_CONNECTION_KEYS if name.endswith("DATABASE_URL")}
        evidence["stages"] = [item for item in evidence["stages"] if item.get("stage") != name]
        evidence["stages"].append(record)
        print(json.dumps(record, sort_keys=True), flush=True)
        EVIDENCE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = EVIDENCE.with_suffix(".tmp")
        temporary.write_text(json.dumps(evidence, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        os.chmod(temporary, 0o600)
        temporary.replace(EVIDENCE)
        if record["status"] != "PASS":
            failure_seen = True
            # Continue independent suites so one failure does not discard unrelated evidence.
    if not failure_seen:
        cleanup = _stage(
            "remove_completed_testing_volumes",
            [sys.executable, "-m", "tasks.testing.bootstrap_testing", "--cleanup", "--remove-volumes"],
            120,
            env=stack_environment,
            cwd=ROOT,
        )
        cleanup["fixture_fingerprint"] = _fixture_fingerprint()
        evidence["stages"].append(cleanup)
        print(json.dumps(cleanup, sort_keys=True), flush=True)
        temporary = EVIDENCE.with_suffix(".tmp")
        temporary.write_text(json.dumps(evidence, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        os.chmod(temporary, 0o600)
        temporary.replace(EVIDENCE)
        if cleanup["status"] != "PASS":
            failure_seen = True
    return 1 if failure_seen else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resume", action="store_true", help="skip stages passed for the same candidate SHA")
    parser.add_argument("--skip-load", action="store_true", help="do not start the 358-user, 40-minute acceptance profile")
    parser.add_argument("--ramp-seconds", type=int, default=600, help="progressive load ramp duration; default 10 minutes")
    parser.add_argument("--verify-postgresql-16", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        if args.verify_postgresql_16:
            _validate_host()
            result = _verify_postgresql_16()
            print(json.dumps({"stage": "verify_postgresql_16", "status": "PASS", "databases": result}, sort_keys=True))
            return 0
        if not 1 <= args.ramp_seconds <= 3600:
            parser.error("--ramp-seconds must be between 1 and 3600")
        return run(resume=args.resume, skip_load=args.skip_load, ramp_seconds=args.ramp_seconds)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"stage": "preflight", "status": "BLOCKED", "reason": str(exc)}, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
