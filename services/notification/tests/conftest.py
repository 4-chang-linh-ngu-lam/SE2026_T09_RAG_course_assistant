import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from notification_service import models  # noqa: F401
from notification_service.db import Base


@pytest.fixture
def session_factory(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'notification.sqlite'}",
        execution_options={"schema_translate_map": {"notification": None}},
    )
    Base.metadata.create_all(engine)
    yield sessionmaker(engine, expire_on_commit=False)
    engine.dispose()
