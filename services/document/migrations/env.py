import os
import sys
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool, text

REPOSITORY_ROOT = next(
    parent
    for parent in Path(__file__).resolve().parents
    if (parent / "services").is_dir()
)
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from services.document.metadata import Base as DocumentBase
from services.rag.worker.job_models import Base as WorkerBase

config = context.config
url = os.environ.get("DOCUMENT_DATABASE_URL")
if not url:
    raise RuntimeError("DOCUMENT_DATABASE_URL is required for Document migrations")
config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))


def include_name(name, type_, parent_names):
    return type_ != "schema" or name == "document"


def run_migrations_offline() -> None:
    context.configure(
        url=url,
        target_metadata=[DocumentBase.metadata, WorkerBase.metadata],
        literal_binds=True,
        version_table_schema="document",
        include_schemas=True,
        include_name=include_name,
    )
    with context.begin_transaction():
        context.execute("CREATE SCHEMA IF NOT EXISTS document")
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection, connection.begin():
        connection.execute(text("SELECT pg_advisory_xact_lock(7324519002)"))
        connection.execute(text("CREATE SCHEMA IF NOT EXISTS document"))
        connection.execute(text("SET LOCAL search_path TO public"))
        context.configure(
            connection=connection,
            target_metadata=[DocumentBase.metadata, WorkerBase.metadata],
            version_table_schema="document",
            include_schemas=True,
            include_name=include_name,
        )
        with context.begin_transaction():
            context.run_migrations()
    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
