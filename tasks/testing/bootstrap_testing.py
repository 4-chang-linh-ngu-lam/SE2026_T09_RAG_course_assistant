"""Provision and start the isolated Lumi Testing Compose stack."""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TESTING_DIR = ROOT / ".testing"
ENV_FILE = TESTING_DIR / "testing.env"
PROJECT = "lumi-testing"
PROFILES = ("document", "learning", "notification", "ai", "gateway", "testing")


def _log(event: str, status: str, **fields: object) -> None:
    record = {"event": event, "status": status, **fields}
    encoded = json.dumps(record, sort_keys=True)
    print(encoded, flush=True)
    TESTING_DIR.mkdir(mode=0o700, exist_ok=True)
    if os.name == "posix":
        os.chmod(TESTING_DIR, 0o700)
    with (TESTING_DIR / "bootstrap.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(encoded + "\n")


def _run(label: str, command: list[str], *, timeout: int, env: dict[str, str]) -> None:
    started = time.monotonic()
    result = subprocess.run(
        command, cwd=ROOT, env=env, capture_output=True, timeout=timeout, check=False
    )
    elapsed = round(time.monotonic() - started, 2)
    if result.returncode:
        _log(label, "FAIL", exit_code=result.returncode, elapsed_seconds=elapsed)
        raise RuntimeError(f"{label} failed; command output is withheld to avoid leaking runtime configuration")
    _log(label, "PASS", exit_code=0, elapsed_seconds=elapsed)


def _compose_base(env_file: Path, *, include_testing: bool = True) -> list[str]:
    command = [
        "docker",
        "compose",
        "--project-name",
        PROJECT,
        "--env-file",
        str(env_file),
        "-f",
        str(ROOT / "compose.yaml"),
        "-f",
        str(ROOT / "compose.testing.yaml"),
    ]
    if env_file.is_file() and _testing_env_values(env_file).get("TESTING_AI_PROFILE") == "bounded-real":
        command.extend(("-f", str(ROOT / "compose.testing.real-ai.yaml")))
    profiles = PROFILES if include_testing else tuple(
        profile for profile in PROFILES if profile != "testing"
    )
    for profile in profiles:
        command.extend(("--profile", profile))
    return command


def _provision_configuration() -> None:
    venv_root = TESTING_DIR / "provision-venv"
    builder = venv.EnvBuilder(with_pip=True)
    if not (venv_root / "bin/python").is_file():
        builder.create(venv_root)
    python = venv_root / "bin" / "python"
    package_copy = TESTING_DIR / "service-auth-source"
    if not (package_copy / "pyproject.toml").is_file():
        shutil.copytree(
            ROOT / "packages/service-auth",
            package_copy,
            ignore=shutil.ignore_patterns(".git", "__pycache__", "*.egg-info"),
            dirs_exist_ok=True,
        )
    _run(
        "install_testing_python_dependencies",
        [
            str(python),
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "-r",
            str(ROOT / "tasks/testing/requirements.txt"),
            str(package_copy),
        ],
        timeout=300,
        env=os.environ.copy(),
    )
    code = (
        "import sys; from pathlib import Path; "
        "from tasks.testing.provision_service_jwt import provision; "
        "provision(Path(sys.argv[1]), set_container_owner=True)"
    )
    _run(
        "generate_service_jwt_keys",
        [str(python), "-c", code, str(TESTING_DIR)],
        timeout=60,
        env=os.environ.copy(),
    )


def _testing_python() -> str:
    python = TESTING_DIR / "provision-venv" / "bin" / "python"
    if not python.is_file():
        raise RuntimeError("Testing Python environment has not been provisioned")
    return str(python)


def _remove_synthetic_fixture_manifests() -> None:
    for path in (
        TESTING_DIR / "fixtures" / "core-manifest.json",
        TESTING_DIR / "fixtures" / "system-manifest.json",
    ):
        if path.exists() and path.is_file():
            path.unlink()
    for path in TESTING_DIR.glob("load-fixture-*.json"):
        if path.is_file():
            path.unlink()
    (TESTING_DIR / "load-fixture.json").unlink(missing_ok=True)


def _validate_existing_configuration() -> None:
    if not ENV_FILE.is_file():
        raise RuntimeError("Generated Testing env file is missing")
    if ENV_FILE.stat().st_mode & 0o777 != 0o600:
        raise RuntimeError("Generated Testing env file permissions are not 0600")
    keys_dir = TESTING_DIR / "secrets"
    public_dir = keys_dir / "public"
    service_uids = (
        ("core", 10001),
        ("document", 10002),
        ("learning", 10003),
        ("notification", 10004),
        ("ai", 10002),
    )
    for service, uid in service_uids:
        private_key = keys_dir / f"{service}.key"
        public_key = public_dir / f"{service}.pem"
        if not private_key.is_file() or not public_key.is_file():
            raise RuntimeError("Generated Testing Service JWT key set is incomplete")
        if private_key.stat().st_mode & 0o777 != 0o600 or private_key.stat().st_uid != uid:
            raise RuntimeError("Generated Testing private-key ownership or mode is invalid")
    if _testing_env_values().get("TESTING_AI_PROFILE") == "bounded-real":
        _prepare_openrouter_key()
    _prepare_openrouter_budget_ledger()


def _testing_env_values(path: Path = ENV_FILE) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.lstrip().startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[name] = value
    return values


def _prepare_openrouter_key() -> None:
    key_path = TESTING_DIR / "openrouter.key"
    try:
        key = key_path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        raise RuntimeError("Testing OpenRouter key file is missing or unreadable") from None
    if not re.fullmatch(r"sk-or-v1-[0-9a-f]{64}", key):
        raise RuntimeError("Testing OpenRouter key file has an invalid format")
    if os.name == "posix":
        os.chmod(key_path, 0o400)
        os.chown(key_path, 10002, -1)


def _prepare_openrouter_budget_ledger() -> None:
    from decimal import Decimal

    sys.path.insert(0, str(ROOT / "services/ai"))
    try:
        from app.runtime.openrouter_budget import OpenRouterBudget

        values = _testing_env_values()
        ledger_path = TESTING_DIR / "openrouter-budget" / "budget.sqlite3"
        OpenRouterBudget(
            ledger_path,
            budget_usd=Decimal(values.get("AI_OPENROUTER_BUDGET_USD", "2.50")),
            prompt_price_per_million=Decimal(values.get("LLM_OPENROUTER_MAX_PROMPT_PRICE", "2.50")),
            completion_price_per_million=Decimal(values.get("LLM_OPENROUTER_MAX_COMPLETION_PRICE", "15.00")),
            max_concurrent_requests=int(values.get("AI_OPENROUTER_MAX_CONCURRENT_REQUESTS", "1")),
            max_requests_per_minute=int(values.get("AI_OPENROUTER_MAX_REQUESTS_PER_MINUTE", "1")),
            provider_quota_verified=values.get("AI_OPENROUTER_PROVIDER_QUOTA_VERIFIED", "false").lower() == "true",
            provider_rpm_limit=int(values["AI_OPENROUTER_PROVIDER_RPM_LIMIT"])
            if values.get("AI_OPENROUTER_PROVIDER_RPM_LIMIT")
            else None,
            provider_tpm_limit=int(values["AI_OPENROUTER_PROVIDER_TPM_LIMIT"])
            if values.get("AI_OPENROUTER_PROVIDER_TPM_LIMIT")
            else None,
            billing_safety_confirmed=values.get("AI_OPENROUTER_BILLING_SAFETY_CONFIRMED", "false").lower() == "true",
            reconcile_limits=(
                values.get("TESTING_AI_PROFILE") == "bounded-real"
                and values.get("TESTING_AI_PROVIDER_QUOTA_VERIFIED", "false").lower() == "true"
                and values.get("TESTING_AI_BILLING_SAFETY_CONFIRMED", "false").lower() == "true"
            ),
        )
    finally:
        sys.path.pop(0)
    if os.name == "posix":
        os.chmod(ledger_path, 0o600)
        os.chown(ledger_path, 10002, -1)
        os.chmod(ledger_path.parent, 0o700)
        os.chown(ledger_path.parent, 10002, -1)


def _available_memory_bytes() -> int:
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) * 1024
    raise RuntimeError("Cannot read Linux available-memory information")


def _cgroup_resource_limits() -> tuple[int | None, int | None]:
    cpu_limit = None
    memory_available = None
    cpu_max = Path("/sys/fs/cgroup/cpu.max")
    memory_max = Path("/sys/fs/cgroup/memory.max")
    memory_current = Path("/sys/fs/cgroup/memory.current")
    try:
        quota_text, period_text = cpu_max.read_text(encoding="ascii").split()
        if quota_text != "max":
            cpu_limit = int(float(quota_text) / int(period_text))
    except (OSError, ValueError, ZeroDivisionError):
        pass
    try:
        limit_text = memory_max.read_text(encoding="ascii").strip()
        if limit_text != "max":
            memory_available = max(0, int(limit_text) - int(memory_current.read_text(encoding="ascii")))
    except (OSError, ValueError):
        pass
    return cpu_limit, memory_available


def _require_ubuntu_2404() -> None:
    values = {}
    for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
        if "=" in line:
            name, value = line.split("=", 1)
            values[name] = value.strip('"')
    if values.get("ID") != "ubuntu" or values.get("VERSION_ID") != "24.04":
        raise RuntimeError("Testing bootstrap requires Ubuntu 24.04")


def preflight(*, check_privileges: bool = True) -> dict[str, object]:
    if platform.system() != "Linux":
        raise RuntimeError("Testing bootstrap requires the isolated Ubuntu/Linux host")
    _require_ubuntu_2404()
    if sys.version_info < (3, 12):
        raise RuntimeError("Python 3.12 or newer is required")
    if check_privileges and os.geteuid() != 0:
        raise RuntimeError("Run Testing provisioning as root so service keys can use container UID ownership")
    if shutil.which("docker") is None:
        raise RuntimeError("Docker Engine CLI is not installed")
    disk_free = shutil.disk_usage(ROOT).free
    cpu_limit, cgroup_memory_available = _cgroup_resource_limits()
    host_cpu_count = os.cpu_count() or 0
    cpu_count = min(host_cpu_count, cpu_limit) if cpu_limit is not None else host_cpu_count
    host_memory_available = _available_memory_bytes()
    memory_available = (
        min(host_memory_available, cgroup_memory_available)
        if cgroup_memory_available is not None
        else host_memory_available
    )
    gpu_summary = []
    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        gpu_result = subprocess.run(
            [nvidia_smi, "--query-gpu=name,memory.total", "--format=csv,noheader"],
            capture_output=True,
            timeout=10,
            check=False,
        )
        if gpu_result.returncode == 0:
            gpu_summary = [line.strip() for line in gpu_result.stdout.decode("utf-8", errors="replace").splitlines() if line.strip()]
    if cpu_count < 8 or memory_available < 16 * 1024**3 or disk_free < 100 * 1024**3:
        raise RuntimeError("Testing host is below the prepared minimum of 8 vCPU, 16 GiB available RAM, and 100 GiB free disk")
    return {
        "python": platform.python_version(),
        "cpu_count": cpu_count,
        "memory_available_gib": round(memory_available / 1024**3, 2),
        "disk_free_gib": round(disk_free / 1024**3, 2),
        "cgroup_cpu_limit": cpu_limit,
        "gpu_visible": bool(gpu_summary),
        "gpus": gpu_summary,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cleanup", action="store_true", help="Stop and remove the isolated Testing stack")
    parser.add_argument("--remove-volumes", action="store_true", help="Also remove this Compose project's synthetic database/index volumes")
    parser.add_argument("--controlled-ai", action="store_true", help="Explicitly enable the keyless deterministic AI provider for Testing only")
    args = parser.parse_args()

    if args.remove_volumes and not args.cleanup:
        parser.error("--remove-volumes requires --cleanup")
    try:
        if args.cleanup:
            if not ENV_FILE.is_file():
                raise RuntimeError("No generated Testing environment exists")
            command = _compose_base(ENV_FILE) + ["down"]
            if args.remove_volumes:
                command.append("--volumes")
            _run("cleanup", command, timeout=90, env=os.environ.copy())
            if args.remove_volumes:
                _remove_synthetic_fixture_manifests()
            return 0

        resources = preflight()
        _run("docker_daemon", ["docker", "info", "--format", "{{.ServerVersion}}"], timeout=20, env=os.environ.copy())
        _run("compose_version", ["docker", "compose", "version", "--short"], timeout=10, env=os.environ.copy())
        if args.controlled_ai:
            os.environ["AI_TESTING_CONTROLLED_GENERATOR_ENABLED"] = "true"
            os.environ["AI_TESTING_GENERATOR_FAULT_MODE"] = "none"
            os.environ["AI_TESTING_LLAMA_MODE"] = "disabled"
            os.environ["AI_TESTING_LLM_API_BASE"] = ""
            os.environ["AI_TESTING_LLM_API_KEY"] = ""
            os.environ["AI_TESTING_LLM_API_KEY_FILE"] = ""
        compose_env = os.environ.copy()
        TESTING_DIR.mkdir(mode=0o750, exist_ok=True)
        fixture_dir = TESTING_DIR / "fixtures"
        fixture_dir.mkdir(mode=0o700, exist_ok=True)
        if os.name == "posix":
            os.chmod(fixture_dir, 0o700)
            os.chown(fixture_dir, 10001, -1)
        if ENV_FILE.exists():
            _validate_existing_configuration()
            _log("testing_configuration", "PASS", action="reused")
        else:
            if (TESTING_DIR / "secrets").exists():
                raise RuntimeError("Partial Testing key output exists; refusing to overwrite it")
            _provision_configuration()
            _validate_existing_configuration()
            _log("testing_configuration", "PASS", action="generated")
        (TESTING_DIR / "models").mkdir(mode=0o750, exist_ok=True)
        env = compose_env
        env["COMPOSE_PARALLEL_LIMIT"] = "1"
        compose = _compose_base(ENV_FILE)
        _log("preflight", "PASS", controlled_ai=args.controlled_ai, **resources)
        _run("compose_config", compose + ["config", "--quiet"], timeout=30, env=env)
        _run("build_images", compose + ["build"], timeout=1500, env=env)
        _run(
            "start_stack_and_migrate",
            _compose_base(ENV_FILE, include_testing=False)
            + ["up", "--detach", "--wait", "--wait-timeout", "900"],
            timeout=1200,
            env=env,
        )
        _run(
            "seed_synthetic_core_fixture",
            compose + ["run", "--rm", "core-seed"],
            timeout=900,
            env=env,
        )
        fixture_producer = subprocess.run(
            [_testing_python(), "-m", "tasks.testing.fixture_producer"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            timeout=900,
            check=False,
        )
        if fixture_producer.returncode:
            _log("synthetic_fixture_producer", "BLOCKED", exit_code=fixture_producer.returncode)
        else:
            try:
                fixture_record = json.loads(fixture_producer.stdout.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                _log("synthetic_fixture_producer", "PARTIAL", evidence="invalid_json")
            else:
                _log(
                    "synthetic_fixture_producer",
                    str(fixture_record.get("status", "UNKNOWN")),
                    user_count=fixture_record.get("user_count"),
                    resource_keys=sorted(fixture_record.get("resource_ids", {})),
                )
        smoke = subprocess.run(
            [_testing_python(), str(ROOT / "tasks/testing/e2e_smoke.py"), "--env-file", str(ENV_FILE)],
            cwd=ROOT,
            env=env,
            capture_output=True,
            timeout=90,
            check=False,
        )
        if smoke.returncode:
            _log("runtime_smoke", "FAIL", exit_code=smoke.returncode)
            raise RuntimeError("Runtime smoke failed; synthetic database volumes are preserved for investigation")
        smoke_records = []
        for line in smoke.stdout.decode("utf-8", errors="replace").splitlines():
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                _log("runtime_smoke_output", "PARTIAL")
            else:
                smoke_records.append(record)
                _log("runtime_smoke_case", str(record.get("status", "UNKNOWN")), scenario=record.get("scenario"))
        smoke_status = (
            "PARTIAL"
            if any(record.get("status") in {"BLOCKED", "NOT_RUN"} for record in smoke_records)
            else "PASS"
        )
        _log("runtime_smoke", smoke_status)
        _log("bootstrap_complete", smoke_status, compose_project=PROJECT)
        return 0
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        _log("bootstrap", "BLOCKED", reason=str(error))
        return 1


if __name__ == "__main__":
    sys.exit(main())
