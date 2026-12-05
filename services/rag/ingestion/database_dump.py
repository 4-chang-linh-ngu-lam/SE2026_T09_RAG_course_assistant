"""Password-safe PostgreSQL dump and restore subprocess boundaries."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


def _connection(url: str) -> tuple[list[str], dict[str, str], tuple[str, int, str]]:
    value = make_url(url)
    if not value.username or not value.database:
        raise ValueError("database URL must include username and database")
    host = value.host or "localhost"
    port = value.port or 5432
    arguments = [
        "--no-password",
        "--host",
        host,
        "--port",
        str(port),
        "--username",
        value.username,
        "--dbname",
        value.database,
    ]
    environment = os.environ.copy()
    if value.password:
        environment["PGPASSWORD"] = value.password
    query = dict(value.query)
    if query.get("sslmode"):
        environment["PGSSLMODE"] = query["sslmode"]
    if query.get("connect_timeout"):
        environment["PGCONNECT_TIMEOUT"] = query["connect_timeout"]
    return arguments, environment, (host, port, value.database)


def _operator_error(tool: str, schema: str, result, environment) -> RuntimeError:
    detail = (result.stderr or "")[-2000:]
    password = environment.get("PGPASSWORD")
    if password:
        detail = detail.replace(password, "[redacted]")
    return RuntimeError(f"{tool} failed for schema {schema}: {detail}")


def dump_schema(url: str, schema: str, destination: str | Path) -> None:
    arguments, environment, _ = _connection(url)
    result = subprocess.run(
        [
            "pg_dump",
            *arguments,
            "--format=custom",
            "--schema",
            schema,
            "--file",
            str(destination),
        ],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=3600,
    )
    if result.returncode:
        raise _operator_error("pg_dump", schema, result, environment)


def restore_schema(url: str, schema: str, source: str | Path) -> None:
    if schema not in {"document", "ai"}:
        raise ValueError("unsupported restore schema")
    engine = create_engine(url)
    try:
        with engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
    finally:
        engine.dispose()
    arguments, environment, _ = _connection(url)
    result = subprocess.run(
        [
            "pg_restore",
            *arguments,
            "--exit-on-error",
            "--no-owner",
            "--schema",
            schema,
            str(source),
        ],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=3600,
    )
    if result.returncode:
        raise _operator_error("pg_restore", schema, result, environment)


def database_identity(url: str) -> tuple[str, int, str]:
    return _connection(url)[2]
