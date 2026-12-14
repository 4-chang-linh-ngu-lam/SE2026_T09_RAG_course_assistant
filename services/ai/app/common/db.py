from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from uuid import UUID, uuid4

from fastapi import Request
from sqlalchemy import DateTime, MetaData, create_engine, func, inspect, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from app.common.errors import AppError
from app.config import Settings

SCHEMA = "ai"
AI_SCHEMA_REVISION = "0010_ai_document_ingestion_jobs"
AI_COMPATIBLE_SCHEMA_REVISIONS = frozenset(
    {"0009_ai_runtime_compatibility", AI_SCHEMA_REVISION}
)
MIGRATION_LOCK = 41_900_281_055


class Base(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA)


class UUIDPrimaryKey:
    id: Mapped[UUID] = mapped_column(
        primary_key=True, default=uuid4, server_default=text("gen_random_uuid()")
    )


class CreatedAt:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class UpdatedAt:
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


def database_connect_args(settings: Settings) -> dict:
    return {
        "options": "-c timezone=UTC -c search_path=public",
        "connect_timeout": settings.ai_database_connect_timeout_seconds,
    }


class Database:
    def __init__(self, settings: Settings):
        if settings.ai_database_url is None:
            raise ValueError("AI_DATABASE_URL is required")
        self.engine = create_engine(
            settings.ai_database_url.get_secret_value(),
            pool_pre_ping=True,
            hide_parameters=True,
            pool_size=settings.ai_database_pool_size,
            max_overflow=settings.ai_database_max_overflow,
            pool_timeout=settings.ai_database_pool_timeout_seconds,
            connect_args=database_connect_args(settings),
        )
        self.SessionLocal = sessionmaker(bind=self.engine, autoflush=False, expire_on_commit=False)

    def ping(self) -> None:
        with self.engine.connect() as connection:
            revisions = connection.scalars(
                text("SELECT version_num FROM ai.alembic_version")
            ).all()
            if len(revisions) != 1 or revisions[0] not in AI_COMPATIBLE_SCHEMA_REVISIONS:
                raise SQLAlchemyError("AI schema requires an upgrade to the current revision")
            columns = {
                column["name"]
                for column in inspect(connection).get_columns("ingestion_jobs", schema=SCHEMA)
            }
            required = {
                "local_job_id",
                "document_id",
                "version_id",
                "idempotency_key",
                "file_url",
                "file_headers",
                "status",
                "run_id",
                "heartbeat_at",
                "attempts",
                "next_action_at",
                "index_ref",
                "error_code",
                "id",
                "created_at",
                "updated_at",
            }
            if not required <= columns:
                raise SQLAlchemyError("AI ingestion schema is unavailable")

    def close(self) -> None:
        self.engine.dispose()


def get_db(request: Request) -> Iterator[Session]:
    database: Database | None = request.app.state.database
    if database is None:
        raise AppError(503)
    with database.SessionLocal() as session:
        yield session


@contextmanager
def transaction(session: Session) -> Iterator[Session]:
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
