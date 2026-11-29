from alembic import context
from sqlalchemy import engine_from_config, pool

import learning_service.models  # noqa: F401
from learning_service.config import settings
from learning_service.db import Base

config = context.config
target_metadata = Base.metadata


def run_migrations_offline():
    if settings.database_url is None:
        raise RuntimeError("LEARNING_DATABASE_URL is required for migrations")
    context.configure(
        url=settings.database_url.get_secret_value(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_schemas=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    if settings.database_url is None:
        raise RuntimeError("LEARNING_DATABASE_URL is required for migrations")
    config.set_main_option("sqlalchemy.url", settings.database_url.get_secret_value())
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_schemas=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
