from notification_service import worker_main


def test_notification_worker_once_mode_executes_one_batch(monkeypatch):
    calls = []

    class Worker:
        def __init__(self, *_args):
            pass

        def execute_once(self):
            calls.append("execute")
            return True

        def close(self):
            calls.append("close")

    monkeypatch.setattr(worker_main, "NotificationWorker", Worker)
    monkeypatch.setattr(worker_main.database, "session_factory", lambda: object())
    monkeypatch.setattr(worker_main.database, "dispose", lambda: calls.append("dispose"))

    worker_main.main(["--once"])
    assert calls == ["execute", "close", "dispose"]
