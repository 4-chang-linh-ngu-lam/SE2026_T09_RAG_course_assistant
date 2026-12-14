from app.__main__ import main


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
