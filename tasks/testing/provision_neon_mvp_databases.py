"""Provision isolated per-service Neon databases and publish their URLs."""

from __future__ import annotations

import argparse
import os
import re
import secrets
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from tasks.testing.gcloud_cli import run_gcloud
from tasks.testing.provision_service_jwt import _restrict_windows_acl

PROJECT = "lumi-mvp-se2026-20261205"
SERVICES = ("core", "document", "learning", "notification", "ai")
PG_IDENTIFIER = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


@dataclass(frozen=True)
class OwnerConnection:
    host: str
    port: int
    username: str
    password: str
    database: str


def parse_owner_url(value: str) -> OwnerConnection:
    raw = value.strip()
    if raw.startswith("DATABASE_URL="):
        raw = raw.removeprefix("DATABASE_URL=").strip().strip("\"'")
    parsed = urlsplit(raw)
    if parsed.scheme not in {"postgres", "postgresql"}:
        raise ValueError("Neon owner URL must use PostgreSQL")
    host = parsed.hostname or ""
    username = unquote(parsed.username or "")
    password = unquote(parsed.password or "")
    database = unquote(parsed.path.removeprefix("/"))
    if not host.endswith(".neon.tech") or not username or not password:
        raise ValueError("Owner URL must include Neon host and credentials")
    if username != "neondb_owner" or database != "neondb":
        raise ValueError("Owner URL must target the isolated Neon neondb_owner/neondb endpoint")
    if parsed.port not in (None, 5432):
        raise ValueError("Unexpected Neon PostgreSQL port")
    if parse_qs(parsed.query).get("sslmode", [None])[-1] != "require":
        raise ValueError("Neon owner URL must require TLS with sslmode=require")
    if any(c in host + username + password for c in "\r\n\0"):
        raise ValueError("Invalid PostgreSQL connection fields")
    return OwnerConnection(host, parsed.port or 5432, username, password, database)


def quote_ident(value: str) -> str:
    if not PG_IDENTIFIER.fullmatch(value):
        raise ValueError("Invalid PostgreSQL identifier")
    return f'"{value}"'


def quote_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def service_names(service: str) -> tuple[str, str, str]:
    if service not in SERVICES:
        raise ValueError("Unsupported MVP database service")
    return (f"lumi_mvp_{service}", f"lumi_{service}_migrator", f"lumi_{service}_runtime")


def role_creation_sql(service: str, migration_password: str, runtime_password: str) -> str:
    _, migrator, runtime = service_names(service)
    return "\n".join(
        (
            "CREATE ROLE " + quote_ident(migrator) + " LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT PASSWORD " + quote_literal(migration_password) + ";",
            "CREATE ROLE " + quote_ident(runtime) + " LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT PASSWORD " + quote_literal(runtime_password) + ";",
        )
    ) + "\n"


def create_role_sql(username: str, password: str) -> str:
    return (
        "CREATE ROLE "
        + quote_ident(username)
        + " LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT PASSWORD "
        + quote_literal(password)
        + ";\n"
    )


def database_access_sql(service: str) -> str:
    database, migrator, runtime = service_names(service)
    return "\n".join(
        (
            "REVOKE CONNECT, TEMPORARY ON DATABASE " + quote_ident(database) + " FROM PUBLIC;",
            "GRANT CONNECT ON DATABASE " + quote_ident(database) + " TO " + quote_ident(migrator) + ", " + quote_ident(runtime) + ";",
            "GRANT CREATE ON DATABASE " + quote_ident(database) + " TO " + quote_ident(migrator) + ";",
        )
    ) + "\n"


def database_creation_sql(service: str) -> str:
    database, _migrator, _runtime = service_names(service)
    return f"CREATE DATABASE {quote_ident(database)} OWNER {quote_ident('neondb_owner')};\n"


def database_schema_owner_sql(service: str) -> str:
    schema = service_names(service)[0].removeprefix("lumi_mvp_")
    _database, migrator, runtime = service_names(service)
    schema_id = quote_ident(schema)
    return "\n".join(
        (
            "CREATE SCHEMA IF NOT EXISTS " + schema_id + " AUTHORIZATION " + quote_ident(migrator) + ";",
            "REVOKE ALL PRIVILEGES ON SCHEMA " + schema_id + " FROM PUBLIC;",
            "GRANT USAGE ON SCHEMA " + schema_id + " TO " + quote_ident(runtime) + ";",
        )
    ) + "\n"


def role_and_database_sql(service: str, migration_password: str, runtime_password: str) -> str:
    return (
        role_creation_sql(service, migration_password, runtime_password)
        + database_creation_sql(service)
        + database_access_sql(service)
    )


def database_grants_sql(service: str) -> str:
    schema = service_names(service)[0].removeprefix("lumi_mvp_")
    _database, migrator, runtime = service_names(service)
    schema_id = quote_ident(schema)
    return "\n".join(
        (
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA " + schema_id + " TO " + quote_ident(runtime) + ";",
            "GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA " + schema_id + " TO " + quote_ident(runtime) + ";",
            "ALTER DEFAULT PRIVILEGES FOR ROLE " + quote_ident(migrator) + " IN SCHEMA " + schema_id + " GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO " + quote_ident(runtime) + ";",
            "ALTER DEFAULT PRIVILEGES FOR ROLE " + quote_ident(migrator) + " IN SCHEMA " + schema_id + " GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO " + quote_ident(runtime) + ";",
            "SELECT current_database();",
        )
    ) + "\n"


def pgpass_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace(":", "\\:").replace("\n", "\\n").replace("\r", "\\r")


def _is_pg_true(value: str) -> bool:
    return value.strip().lower() in {"t", "true", "1"}


def url_for(connection: OwnerConnection, database: str, username: str, password: str) -> str:
    return (
        "postgresql+psycopg://"
        + quote(username, safe="")
        + ":"
        + quote(password, safe="")
        + "@"
        + connection.host
        + ":"
        + str(connection.port)
        + "/"
        + database
        + "?sslmode=require"
    )


def _read_protected_urls(output_dir: Path, connection: OwnerConnection) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    expected = set()
    for service in SERVICES:
        expected.add(f"lumi-mvp-{service}-migration-database-url.url")
        expected.add(f"lumi-mvp-{service}-database-url.url")
    if not output_dir.is_dir():
        raise FileNotFoundError("Protected Neon URL directory is unavailable")
    paths = {path.name: path for path in output_dir.glob("*.url") if path.is_file()}
    if set(paths) != expected:
        raise RuntimeError("Protected Neon URL directory does not contain the complete expected URL set")
    urls: dict[str, str] = {}
    credentials: dict[str, tuple[str, str]] = {}
    for service in SERVICES:
        database, migrator, runtime = service_names(service)
        service_passwords = {}
        for kind, username in (("migration", migrator), ("runtime", runtime)):
            secret_name = (
                f"lumi-mvp-{service}-migration-database-url"
                if kind == "migration"
                else f"lumi-mvp-{service}-database-url"
            )
            value = paths[f"{secret_name}.url"].read_text(encoding="utf-8").strip()
            parsed = urlsplit(value)
            if (
                parsed.scheme != "postgresql+psycopg"
                or parsed.hostname != connection.host
                or parsed.port != connection.port
                or unquote(parsed.username or "") != username
                or unquote(parsed.path.removeprefix("/")) != database
                or parse_qs(parsed.query).get("sslmode", [None])[-1] != "require"
            ):
                raise RuntimeError("Protected Neon URL metadata is inconsistent with the owner endpoint")
            password = unquote(parsed.password or "")
            if not password:
                raise RuntimeError("Protected Neon URL is missing a password")
            service_passwords[kind] = password
            urls[secret_name] = value
        credentials[service] = (service_passwords["migration"], service_passwords["runtime"])
    return urls, credentials


def _write_private_file(path: Path, content: str) -> None:
    if os.name == "nt" and path.exists():
        _restrict_windows_acl(path, "F")
    path.write_text(content, encoding="utf-8")
    os.chmod(path, 0o600)
    if os.name == "nt":
        _restrict_windows_acl(path, "R")


def _psql_args(connection: OwnerConnection, *, database: str, username: str) -> list[str]:
    executable = shutil.which("psql")
    if executable is None:
        raise FileNotFoundError("PostgreSQL psql client is required")
    return [
        executable,
        "--no-psqlrc",
        "--no-password",
        "--quiet",
        "--tuples-only",
        "--no-align",
        "--set=ON_ERROR_STOP=1",
        "--host",
        connection.host,
        "--port",
        str(connection.port),
        "--username",
        username,
        "--dbname",
        database,
    ]


def _run_psql(
    connection: OwnerConnection,
    *,
    database: str,
    username: str,
    pgpass_file: Path,
    sql: str,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.pop("PGPASSWORD", None)
    env.pop("PGSERVICE", None)
    env.pop("PGSERVICEFILE", None)
    env.update({"PGPASSFILE": str(pgpass_file), "PGSSLMODE": "require", "PGCONNECT_TIMEOUT": "10"})
    result = subprocess.run(
        _psql_args(connection, database=database, username=username),
        input=sql,
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
        env=env,
    )
    if check and result.returncode != 0:
        raise RuntimeError("Neon PostgreSQL operation failed; SQL and credentials were withheld")
    return result


def provision(
    owner_url_file: Path,
    output_dir: Path,
    *,
    upload_secret_versions: bool,
) -> tuple[int, str]:
    if os.name == "nt":
        _restrict_windows_acl(owner_url_file, "R")
    connection = parse_owner_url(owner_url_file.read_text(encoding="utf-8"))
    output_dir = output_dir.resolve()
    recovering = output_dir.exists()
    if recovering:
        urls, credentials = _read_protected_urls(output_dir, connection)
    else:
        credentials = {
            service: (secrets.token_urlsafe(36), secrets.token_urlsafe(36)) for service in SERVICES
        }
        urls = {}
        for service, (migration_password, runtime_password) in credentials.items():
            database, migrator, runtime = service_names(service)
            urls[f"lumi-mvp-{service}-migration-database-url"] = url_for(
                connection, database, migrator, migration_password
            )
            urls[f"lumi-mvp-{service}-database-url"] = url_for(
                connection, database, runtime, runtime_password
            )

    pgpass_lines = [
        ":".join(map(pgpass_escape, (connection.host, str(connection.port), "*", connection.username, connection.password)))
    ]
    for service, (migration_password, runtime_password) in credentials.items():
        _, migrator, runtime = service_names(service)
        for username, password in ((migrator, migration_password), (runtime, runtime_password)):
            pgpass_lines.append(
                ":".join(map(pgpass_escape, (connection.host, str(connection.port), "*", username, password)))
            )

    with tempfile.TemporaryDirectory(prefix="lumi-neon-pgpass-") as temporary:
        pgpass_file = Path(temporary) / "pgpass"
        _write_private_file(pgpass_file, "\n".join(pgpass_lines) + "\n")
        probe = _run_psql(
            connection,
            database=connection.database,
            username=connection.username,
            pgpass_file=pgpass_file,
            sql="SELECT current_user || '|' || current_database() || '|' || (current_setting('server_version_num')::int / 10000)::text || '|' || (SELECT rolcreatedb::text || '|' || rolcreaterole::text FROM pg_roles WHERE rolname=current_user);\n",
        )
        fields = probe.stdout.strip().split("|")
        if (
            len(fields) != 5
            or fields[:2] != ["neondb_owner", "neondb"]
            or fields[2] != "16"
            or not all(_is_pg_true(value) for value in fields[3:])
        ):
            raise RuntimeError("Connected Neon endpoint is not the expected PostgreSQL 16 owner database")

        names = [name for service in SERVICES for name in service_names(service)]
        name_sql = ",".join(quote_literal(name) for name in names)
        role_rows = _run_psql(
            connection, database=connection.database, username=connection.username, pgpass_file=pgpass_file,
            sql=(
                "SELECT rolname || '|' || rolcanlogin::text || '|' || rolsuper::text || '|' || rolcreatedb::text || '|' || "
                f"rolcreaterole::text || '|' || rolreplication::text || '|' || rolbypassrls::text || '|' || rolinherit::text FROM pg_roles WHERE rolname IN ({name_sql});\n"
            ),
        ).stdout.strip().splitlines()
        expected_roles = {name for service in SERVICES for name in service_names(service)[1:]}
        existing_role_records = {}
        for row in role_rows:
            name, *flags = row.strip().split("|")
            if name not in expected_roles or flags != ["true", "false", "false", "false", "false", "false", "false"]:
                raise RuntimeError("Existing Neon MVP role has unexpected attributes")
            existing_role_records[name] = True
        database_rows = _run_psql(
            connection, database=connection.database, username=connection.username, pgpass_file=pgpass_file,
            sql=f"SELECT datname || '|' || pg_get_userbyid(datdba) FROM pg_database WHERE datname IN ({name_sql});\n",
        ).stdout.strip().splitlines()
        expected_databases = {service_names(service)[0]: connection.username for service in SERVICES}
        existing_databases = {}
        for row in database_rows:
            name, owner = row.strip().split("|", 1)
            if expected_databases.get(name) != owner:
                raise RuntimeError("Existing Neon MVP database has unexpected owner")
            existing_databases[name] = owner
        if (existing_role_records or existing_databases) and not recovering:
            raise RuntimeError("MVP database or role names already exist without the protected recovery URL set")

        for role_name in existing_role_records:
            _run_psql(
                connection,
                database=connection.database,
                username=role_name,
                pgpass_file=pgpass_file,
                sql="SELECT current_user;\n",
            )

        if upload_secret_versions:
            for secret_name in urls:
                run_gcloud(
                    ["gcloud", "secrets", "describe", secret_name, "--project", PROJECT, "--quiet"],
                    check=True,
                    capture_output=True,
                    timeout=30,
                )
        if not recovering:
            output_dir.mkdir(parents=True, mode=0o700)
            os.chmod(output_dir, 0o700)
            if os.name == "nt":
                _restrict_windows_acl(output_dir, "F", directory=True)
        for secret_name, value in urls.items():
            _write_private_file(output_dir / f"{secret_name}.url", value)

        for service, (migration_password, runtime_password) in credentials.items():
            database, migrator, runtime = service_names(service)
            for role, password in ((migrator, migration_password), (runtime, runtime_password)):
                if role not in existing_role_records:
                    _run_psql(
                        connection,
                        database=connection.database,
                        username=connection.username,
                        pgpass_file=pgpass_file,
                        sql=create_role_sql(role, password),
                    )
                    existing_role_records[role] = True
            if database not in existing_databases:
                _run_psql(
                    connection,
                    database=connection.database,
                    username=connection.username,
                    pgpass_file=pgpass_file,
                    sql=database_creation_sql(service),
                )
                existing_databases[database] = migrator
            _run_psql(
                connection,
                database=connection.database,
                username=connection.username,
                pgpass_file=pgpass_file,
                sql=database_access_sql(service),
            )
            _run_psql(
                connection,
                database=database,
                username=migrator,
                pgpass_file=pgpass_file,
                sql=database_schema_owner_sql(service),
            )
            _run_psql(
                connection,
                database=database,
                username=migrator,
                pgpass_file=pgpass_file,
                sql=database_grants_sql(service),
            )

        for service in SERVICES:
            database, migrator, runtime = service_names(service)
            for username in (migrator, runtime):
                result = _run_psql(
                    connection,
                    database=database,
                    username=username,
                    pgpass_file=pgpass_file,
                    sql="SELECT current_user || '|' || current_database() || '|' || (current_setting('server_version_num')::int / 10000)::text;\n",
                )
                if result.stdout.strip() != f"{username}|{database}|16":
                    raise RuntimeError("Provisioned database identity or PostgreSQL version did not validate")
                for other in SERVICES:
                    other_db = service_names(other)[0]
                    if other_db == database:
                        continue
                    denied = _run_psql(
                        connection,
                        database=other_db,
                        username=username,
                        pgpass_file=pgpass_file,
                        sql="SELECT 1;\n",
                        check=False,
                    )
                    if denied.returncode == 0:
                        raise RuntimeError("Cross-service database connection was unexpectedly permitted")

        if upload_secret_versions:
            for secret_name, value in urls.items():
                versions_result = run_gcloud(
                    ["gcloud", "secrets", "versions", "list", secret_name, "--project", PROJECT, "--format=value(name)"],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                versions = [row.strip() for row in versions_result.stdout.splitlines() if row.strip()]
                if versions:
                    latest = run_gcloud(
                        ["gcloud", "secrets", "versions", "access", "latest", "--secret", secret_name, "--project", PROJECT],
                        check=False,
                        capture_output=True,
                        timeout=30,
                    )
                    if latest.returncode == 0 and latest.stdout == value.encode("utf-8"):
                        continue
                run_gcloud(
                    [
                        "gcloud",
                        "secrets",
                        "versions",
                        "add",
                        secret_name,
                        "--project",
                        PROJECT,
                        "--data-file",
                        str(output_dir / f"{secret_name}.url"),
                        "--quiet",
                    ],
                    check=True,
                    capture_output=True,
                    timeout=60,
                )
    return len(urls), str(output_dir)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner-url-file", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--billing-quota-and-isolation-verified", action="store_true")
    parser.add_argument("--upload-secret-versions", action="store_true")
    args = parser.parse_args()
    if not args.apply:
        connection = parse_owner_url(args.owner_url_file.read_text(encoding="utf-8"))
        print(f"Validated isolated Neon target metadata: host={connection.host}, port={connection.port}, db={connection.database}; no resources changed.")
        return 0
    if not args.billing_quota_and_isolation_verified:
        parser.error("Apply requires verified billing/quota and isolated Neon/GCP project gates")
    if shutil.which("psql") is None:
        parser.error("psql is required to provision and verify PostgreSQL roles")
    count, output_dir = provision(
        args.owner_url_file,
        args.output_dir,
        upload_secret_versions=args.upload_secret_versions,
    )
    print(f"Provisioned {count // 2} isolated Neon service databases and roles; stored {count} URLs under protected Testing path {output_dir}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
