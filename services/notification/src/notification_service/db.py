from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID, uuid4

from sqlalchemy import DateTime, MetaData, create_engine, func
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from notification_service.config import Settings, settings


class Base(DeclarativeBase):
    metadata = MetaData(schema="notification")
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    created_at: Mapped[object] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[object] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class Database:
    def __init__(self, configuration: Settings):
        self.configuration = configuration
        self._engine: Engine | None = None
        self._sessions: sessionmaker[Session] | None = None

    def session_factory(self) -> sessionmaker[Session]:
        if self._sessions is None:
            if self.configuration.database_url is None:
                raise RuntimeError("NOTIFICATION_DATABASE_URL is not configured")
            self._engine = create_engine(
                self.configuration.database_url.get_secret_value(),
                pool_pre_ping=True,
                hide_parameters=True,
                pool_size=5,
                max_overflow=5,
                pool_timeout=3,
                connect_args={"options": "-c timezone=UTC", "connect_timeout": 3},
            )
            self._sessions = sessionmaker(
                bind=self._engine, autoflush=False, expire_on_commit=False
            )
        return self._sessions

    @property
    def engine(self) -> Engine:
        self.session_factory()
        assert self._engine is not None
        return self._engine

    def dispose(self) -> None:
        if self._engine is not None:
            self._engine.dispose()
            self._engine = None
            self._sessions = None


database = Database(settings)


def get_db() -> Iterator[Session]:
    with database.session_factory()() as session:
        yield session


@contextmanager
def transaction(session: Session):
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
