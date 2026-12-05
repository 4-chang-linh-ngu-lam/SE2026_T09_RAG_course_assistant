import pytest

from tasks.testing.provision_neon_mvp_databases import (
    SERVICES,
    OwnerConnection,
    _is_pg_true,
    _read_protected_urls,
    _write_private_file,
    database_access_sql,
    database_grants_sql,
    database_schema_owner_sql,
    parse_owner_url,
    pgpass_escape,
    role_and_database_sql,
    service_names,
    url_for,
)

OWNER_URL = (
    "postgresql://neondb_owner:owner%40pass@ep-mvp.c-1.ap-southeast-1.aws.neon.tech/"
    "neondb?sslmode=require&channel_binding=require"
)


def test_owner_url_parser_requires_isolated_neon_owner_database_and_tls():
    connection = parse_owner_url(OWNER_URL)

    assert connection == OwnerConnection(
        host="ep-mvp.c-1.ap-southeast-1.aws.neon.tech",
        port=5432,
        username="neondb_owner",
        password="owner@pass",
        database="neondb",
    )


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://owner:password@example.com/neondb?sslmode=require",
        "postgresql://other:password@ep-mvp.c-1.ap-southeast-1.aws.neon.tech/neondb?sslmode=require",
        "postgresql://neondb_owner:password@ep-mvp.c-1.ap-southeast-1.aws.neon.tech/other?sslmode=require",
        "postgresql://neondb_owner:password@ep-mvp.c-1.ap-southeast-1.aws.neon.tech/neondb",
        "https://ep-mvp.c-1.ap-southeast-1.aws.neon.tech/neondb",
    ],
)
def test_owner_url_parser_rejects_wrong_target_or_missing_tls(url):
    with pytest.raises(ValueError):
        parse_owner_url(url)


@pytest.mark.parametrize("service", SERVICES)
def test_each_service_has_distinct_database_and_runtime_migration_roles(service):
    database, migrator, runtime = service_names(service)

    assert database == f"lumi_mvp_{service}"
    assert migrator == f"lumi_{service}_migrator"
    assert runtime == f"lumi_{service}_runtime"
    assert len({database, migrator, runtime}) == 3


def test_database_creation_sql_disables_public_connect_and_creates_nonprivileged_roles():
    sql = role_and_database_sql("core", "migration-secret", "runtime-secret")

    assert "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT" in sql
    assert 'OWNER "neondb_owner"' in sql
    assert "REVOKE CONNECT, TEMPORARY ON DATABASE \"lumi_mvp_core\" FROM PUBLIC" in sql
    assert "PASSWORD 'migration-secret'" in sql
    assert "PASSWORD 'runtime-secret'" in sql


def test_database_schema_owner_gives_ddl_to_migrator_and_usage_to_runtime_only():
    sql = database_schema_owner_sql("core")

    assert 'CREATE SCHEMA IF NOT EXISTS "core" AUTHORIZATION "lumi_core_migrator"' in sql
    assert 'REVOKE ALL PRIVILEGES ON SCHEMA "core" FROM PUBLIC' in sql
    assert 'GRANT USAGE ON SCHEMA "core" TO "lumi_core_runtime"' in sql
    assert "GRANT CREATE" not in sql.split("lumi_core_runtime", 1)[-1]


def test_runtime_privileges_are_dml_only_with_dml_default_privileges():
    sql = database_grants_sql("learning")

    assert 'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA "learning"' in sql
    assert 'GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA "learning"' in sql
    assert 'ALTER DEFAULT PRIVILEGES FOR ROLE "lumi_learning_migrator" IN SCHEMA "learning"' in sql
    assert "GRANT CREATE" not in sql


def test_only_migration_role_can_create_schemas_in_its_own_database():
    sql = database_access_sql("core")

    assert 'GRANT CREATE ON DATABASE "lumi_mvp_core" TO "lumi_core_migrator"' in sql
    assert 'GRANT CREATE ON DATABASE "lumi_mvp_core" TO "lumi_core_runtime"' not in sql


def test_service_database_url_encodes_generated_credentials_and_requires_tls():
    connection = parse_owner_url(OWNER_URL)

    url = url_for(connection, "lumi_mvp_ai", "lumi_ai_runtime", "p/a:ss@word")

    assert url == (
        "postgresql+psycopg://lumi_ai_runtime:p%2Fa%3Ass%40word@"
        "ep-mvp.c-1.ap-southeast-1.aws.neon.tech:5432/lumi_mvp_ai?sslmode=require"
    )


def test_pgpass_escapes_delimiter_and_backslash():
    assert pgpass_escape(r"a:b\c") == r"a\:b\\c"


def test_secret_url_file_has_no_trailing_newline(tmp_path):
    payload = "postgresql+psycopg://runtime:secret@example.neon.tech/db?sslmode=require"
    target = tmp_path / "db.url"

    _write_private_file(target, payload)

    assert target.read_bytes() == payload.encode("utf-8")


def test_existing_protected_urls_support_safe_resume_after_partial_creation(tmp_path):
    connection = parse_owner_url(OWNER_URL)
    passwords = {}
    for service in SERVICES:
        database, migrator, runtime = service_names(service)
        for kind, username in (("migration", migrator), ("runtime", runtime)):
            secret_name = (
                f"lumi-mvp-{service}-migration-database-url"
                if kind == "migration"
                else f"lumi-mvp-{service}-database-url"
            )
            password = f"{service}-{kind}-secret"
            passwords[(service, kind)] = password
            tmp_path.joinpath(f"{secret_name}.url").write_text(
                url_for(connection, database, username, password), encoding="utf-8"
            )

    urls, credentials = _read_protected_urls(tmp_path, connection)

    assert len(urls) == 10
    assert credentials["core"] == (passwords[("core", "migration")], passwords[("core", "runtime")])


@pytest.mark.parametrize("value", ["t", "true", "TRUE", "1"])
def test_postgres_boolean_parser_accepts_libpq_text_forms(value):
    assert _is_pg_true(value)


@pytest.mark.parametrize("value", ["f", "false", "FALSE", "0", ""])
def test_postgres_boolean_parser_rejects_disabled_values(value):
    assert not _is_pg_true(value)
