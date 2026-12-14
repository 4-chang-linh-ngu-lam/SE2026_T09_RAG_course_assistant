from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError

from app.common.db import Database


def _database_with_revision(revision: str) -> tuple[Database, object]:
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql("ATTACH DATABASE ':memory:' AS ai")
        connection.exec_driver_sql("CREATE TABLE ai.alembic_version (version_num TEXT NOT NULL)")
        connection.exec_driver_sql(
            "INSERT INTO ai.alembic_version (version_num) VALUES (?)", (revision,)
        )
        connection.exec_driver_sql(
            "CREATE TABLE ai.ingestion_jobs ("
            "local_job_id TEXT, document_id TEXT, version_id TEXT, idempotency_key TEXT, "
            "file_url TEXT, file_headers TEXT, status TEXT, run_id TEXT, heartbeat_at TEXT, "
            "attempts INTEGER, next_action_at TEXT, index_ref TEXT, error_code TEXT, "
            "id TEXT, created_at TEXT, updated_at TEXT)"
        )
    database = object.__new__(Database)
    database.engine = engine
    return database, engine


def test_ping_accepts_existing_ingestion_table_before_additive_revision():
    database, engine = _database_with_revision("0009_ai_runtime_compatibility")
    try:
        database.ping()
    finally:
        engine.dispose()


def test_ping_accepts_new_ai_ingestion_schema_revision():
    database, engine = _database_with_revision("0010_ai_document_ingestion_jobs")
    try:
        database.ping()
    finally:
        engine.dispose()


def test_ping_rejects_legacy_deployed_budget_ledger_revision_until_migrated():
    database, engine = _database_with_revision("0009_external_ai_billing_units")
    try:
        try:
            database.ping()
        except SQLAlchemyError as exc:
            assert "requires an upgrade" in str(exc)
        else:
            raise AssertionError("legacy AI schema must be migrated before serving")
    finally:
        engine.dispose()


def test_ping_rejects_unknown_or_ambiguous_ai_schema_revision():
    database, engine = _database_with_revision("0009_unverified_schema")
    try:
        try:
            database.ping()
        except SQLAlchemyError as exc:
            assert "requires an upgrade" in str(exc)
        else:
            raise AssertionError("unknown AI schema revision must remain fail-closed")
    finally:
        engine.dispose()
