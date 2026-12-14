from alembic import context
from sqlalchemy import create_engine, pool, text

from app.common.db import MIGRATION_LOCK, SCHEMA, database_connect_args
from app.config import Settings
from app.model_registry import load_metadata

_BUDGET_TABLES_MANAGED_BY_SQL = frozenset({
    "external_ai_budget_state",
    "external_ai_budget_reservations",
})
_LEGACY_DEPLOYED_REVISION = "0009_external_ai_billing_units"
_PRE_COMPATIBILITY_REVISION = "0008_ai_merge_budget_index"
_COMPATIBILITY_ADDITIONS = {
    "indexed_document_versions": {"build_requested_at", "build_attempts"},
    "quiz_jobs": {"shortages_json", "job_mode", "blueprint_json", "exam_critic_json"},
    "quiz_unit_fact_cache": None,
}


def _bridge_verified_legacy_revision(connection) -> None:
    """Stamp one known deployed schema lineage before applying additive bridge DDL."""
    if not connection.scalar(text("SELECT to_regclass('ai.alembic_version')")):
        return
    revisions = connection.execute(text("SELECT version_num FROM ai.alembic_version")).scalars().all()
    if revisions != [_LEGACY_DEPLOYED_REVISION]:
        return

    actual: dict[str, set[str]] = {}
    for table_name, column_name in connection.execute(
        text(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'ai'"
        )
    ):
        actual.setdefault(table_name, set()).add(column_name)

    for table in load_metadata().tables.values():
        table_name = table.name
        columns = actual.get(table_name)
        if columns is None:
            if table_name in {"quiz_unit_fact_cache", "ingestion_jobs"}:
                continue
            raise RuntimeError("Legacy AI schema is missing a required table; refusing to stamp")
        missing = {column.name for column in table.columns} - columns
        allowed_missing = _COMPATIBILITY_ADDITIONS.get(table_name, set()) or set()
        if not missing <= allowed_missing:
            raise RuntimeError("Legacy AI schema differs beyond the additive compatibility bridge")

    for table_name, required in {
        "external_ai_budget_state": {
            "singleton", "budget_usd", "max_concurrent_requests", "spent_usd", "reserved_usd"
        },
        "external_ai_budget_reservations": {
            "id", "status", "estimate_usd", "actual_usd", "model", "provider",
            "billing_unit", "billable_units", "unit_price_usd", "created_at", "updated_at"
        },
    }.items():
        if not required <= actual.get(table_name, set()):
            raise RuntimeError("Legacy AI budget schema is incompatible; refusing to stamp")

    connection.execute(
        text("UPDATE ai.alembic_version SET version_num = :revision"),
        {"revision": _PRE_COMPATIBILITY_REVISION},
    )


def include_name(name, type_, parent_names):
    if type_ == "schema":
        return name == SCHEMA
    if type_ == "table":
        return (
            parent_names["schema_name"] == SCHEMA
            and name not in _BUDGET_TABLES_MANAGED_BY_SQL
        )
    return True


options = {
    "target_metadata": load_metadata(),
    "version_table_schema": SCHEMA,
    "include_schemas": True,
    "include_name": include_name,
    "compare_type": True,
}

settings = Settings()
if settings.ai_database_url is None:
    raise RuntimeError("AI_DATABASE_URL is required for migrations")
url = settings.ai_database_url.get_secret_value()


def run_offline() -> None:
    context.configure(url=url, literal_binds=True, **options)
    with context.begin_transaction():
        if context.get_starting_revision_argument() in (None, "base"):
            context.execute("CREATE SCHEMA IF NOT EXISTS ai")
        context.run_migrations()


def run_online() -> None:
    engine = create_engine(
        url,
        poolclass=pool.NullPool,
        hide_parameters=True,
        connect_args=database_connect_args(settings),
    )
    try:
        with engine.begin() as connection:
            connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": MIGRATION_LOCK})
            # A pre-provisioned schema does not need database-level CREATE privileges.
            exists = connection.scalar(text("SELECT 1 FROM pg_namespace WHERE nspname = 'ai'"))
            if not exists:
                connection.execute(text("CREATE SCHEMA IF NOT EXISTS ai"))
            else:
                _bridge_verified_legacy_revision(connection)
            context.configure(connection=connection, **options)
            context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_offline()
else:
    run_online()
