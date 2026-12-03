from learning_service import worker_main


class _Session:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def test_learning_worker_once_mode_runs_one_bounded_cycle(monkeypatch):
    calls = []
    monkeypatch.setattr(worker_main.database, "session_factory", lambda: lambda: _Session())
    monkeypatch.setattr(worker_main, "recover_expired_leases", lambda session: calls.append("recover"))
    monkeypatch.setattr(worker_main, "dispatch_outbox_once", lambda session, dispatch: calls.append("notify"))
    monkeypatch.setattr(worker_main, "submit_expired_attempts_once", lambda session: calls.append("submit"))

    class Worker:
        def execute_once(self, session):
            calls.append("job")
            return True

    class Notifications:
        dispatch = object()

    assert worker_main.run_once(Worker(), Notifications()) is True
    assert calls == ["recover", "job", "notify", "submit"]
