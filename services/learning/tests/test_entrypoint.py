from app.__main__ import main
from app.background_worker import main as worker_main


def test_cloud_run_port_environment_overrides_local_default(monkeypatch):
    captured = {}
    monkeypatch.setenv("PORT", "8200")
    monkeypatch.setattr("app.__main__.uvicorn.run", lambda *args, **kwargs: captured.update(kwargs))

    main()

    assert captured["port"] == 8200
    assert captured["host"] == "0.0.0.0"


def test_local_default_port_is_preserved(monkeypatch):
    captured = {}
    monkeypatch.delenv("PORT", raising=False)
    monkeypatch.setattr("app.__main__.uvicorn.run", lambda *args, **kwargs: captured.update(kwargs))

    main()

    assert captured["port"] == 8003


def test_worker_cli_accepts_bounded_once_mode(monkeypatch):
    import asyncio

    from app import background_worker

    captured = {}
    real_run = asyncio.run

    async def fake_worker(*, once=False):
        captured["once"] = once

    monkeypatch.setattr(background_worker, "run_worker", fake_worker)
    monkeypatch.setattr(background_worker.asyncio, "run", real_run)

    worker_main(["--once"])

    assert captured["once"] is True
