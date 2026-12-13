import asyncio
from types import SimpleNamespace

from app import background_worker
from app.config import Settings


def test_worker_runtime_receives_the_shared_persistent_budget(monkeypatch):
    budget = object()
    database = SimpleNamespace(closed=False)

    def close_database():
        database.closed = True

    database.close = close_database
    expected_database = database
    runtimes = []

    class Runtime:
        def __init__(self, settings, *, database, process_role, external_budget):
            self.settings = settings
            self.database = database
            self.process_role = process_role
            self.external_budget = external_budget
            self.closed = False
            runtimes.append(self)

        async def close(self):
            self.closed = True

    async def run_cycle(*_args, **_kwargs):
        return None

    config = Settings(
        ai_database_url="postgresql+psycopg://ai_test:local-only@localhost:5432/ai_test",
        ai_environment="service",
    )
    monkeypatch.setattr(background_worker, "Database", lambda _settings: database)
    monkeypatch.setattr(
        background_worker,
        "create_openrouter_budget",
        lambda _settings, *, database: budget if database is expected_database else None,
    )
    monkeypatch.setattr(background_worker, "RagRuntime", Runtime)
    monkeypatch.setattr(background_worker, "run_worker_cycle", run_cycle)

    asyncio.run(background_worker.run_worker(config, once=True))

    assert len(runtimes) == 1
    assert runtimes[0].database is database
    assert runtimes[0].process_role == "worker"
    assert runtimes[0].external_budget is budget
    assert runtimes[0].closed is True
    assert database.closed is True
