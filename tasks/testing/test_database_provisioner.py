from __future__ import annotations

import json
import secrets
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "tasks/testing/provision_database.sh"
IMAGE = "postgres:16-alpine"


@dataclass(frozen=True)
class LocalPostgresContainer:
    name: str
    admin_password: str = field(repr=False)


def _docker(command: list[str], *, timeout: int = 20) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["docker", *command],
        cwd=ROOT,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    return result


@pytest.fixture
def postgres16_container():
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("Docker CLI is unavailable")
    if _docker(["info", "--format", "{{.ServerVersion}}"], timeout=10).returncode:
        pytest.skip("Docker daemon is unavailable")
    if _docker(["image", "inspect", IMAGE], timeout=10).returncode:
        pytest.skip("PostgreSQL 16 image is not cached locally")

    name = f"lumi-db-provision-test-{uuid4().hex[:12]}"
    admin_password = secrets.token_hex(24)
    run = _docker(
        [
            "run",
            "--detach",
            "--rm",
            "--network",
            "none",
            "--memory",
            "512m",
            "--cpus",
            "1",
            "--name",
            name,
            "--env",
            "POSTGRES_USER=lumi_testing_admin",
            "--env",
            f"POSTGRES_PASSWORD={admin_password}",
            "--env",
            "POSTGRES_DB=postgres",
            "--env",
            "PGUSER=lumi_testing_admin",
            "--env",
            "PGHOST=localhost",
            "--env",
            f"PGPASSWORD={admin_password}",
            IMAGE,
        ],
        timeout=30,
    )
    assert run.returncode == 0, "Could not start isolated PostgreSQL 16 test container"
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            ready = _docker(["exec", name, "pg_isready", "-U", "lumi_testing_admin", "-d", "postgres"], timeout=5)
            if ready.returncode == 0:
                break
            time.sleep(0.5)
        else:
            pytest.fail("Isolated PostgreSQL 16 container did not become ready")
        copy = _docker(["cp", str(SCRIPT), f"{name}:/tmp/provision_database.sh"], timeout=10)
        assert copy.returncode == 0, "Could not copy the Testing database initializer into its disposable container"
        yield LocalPostgresContainer(name, admin_password)
    finally:
        _docker(["stop", "--time", "5", name], timeout=15)


def _provision(name: str, admin_password: str, database: str, role: str, password: str):
    return _docker(
        [
            "exec",
            "--env",
            "LUMI_ENVIRONMENT=testing",
            "--env",
            f"POSTGRES_PASSWORD={admin_password}",
            "--env",
            f"PGPASSWORD={admin_password}",
            "--env",
            f"APP_DB_NAME={database}",
            "--env",
            f"APP_DB_USER={role}",
            "--env",
            f"APP_DB_PASSWORD={password}",
            name,
            "/bin/sh",
            "/tmp/provision_database.sh",
        ],
        timeout=20,
    )


def test_core_and_ai_databases_are_dedicated_and_retry_safe(postgres16_container):
    name = postgres16_container.name
    admin_password = postgres16_container.admin_password
    core_password = secrets.token_hex(24)
    ai_password = secrets.token_hex(24)

    for database, role, password in (
        ("test_core_bootstrap", "lumi_core", core_password),
        ("lumi_ai", "lumi_ai", ai_password),
        ("test_core_bootstrap", "lumi_core", core_password),
        ("lumi_ai", "lumi_ai", ai_password),
    ):
        result = _provision(name, admin_password, database, role, password)
        assert result.returncode == 0, "Testing DB initialization or idempotent retry failed"
        assert json.loads(result.stdout.decode("utf-8").splitlines()[-1]).get("status") == "database_ready"

    core_login = _docker(
        [
            "exec",
            "--env",
            "PGUSER=lumi_core",
            "--env",
            f"PGPASSWORD={core_password}",
            name,
            "psql",
            "--no-psqlrc",
            "--tuples-only",
            "--no-align",
            "--dbname=test_core_bootstrap",
            "--command=SELECT current_database() || ':' || current_user || ':' || (SELECT rolsuper::int FROM pg_roles WHERE rolname = current_user)",
        ],
        timeout=10,
    )
    assert core_login.returncode == 0
    assert core_login.stdout.decode("ascii").strip() == "test_core_bootstrap:lumi_core:0"

    cross_database = _docker(
        [
            "exec",
            "--env",
            "PGUSER=lumi_core",
            "--env",
            f"PGPASSWORD={core_password}",
            name,
            "psql",
            "--no-psqlrc",
            "--dbname=lumi_ai",
            "--command=SELECT 1",
        ],
        timeout=10,
    )
    assert cross_database.returncode != 0, "Core role unexpectedly connected to the AI database"
