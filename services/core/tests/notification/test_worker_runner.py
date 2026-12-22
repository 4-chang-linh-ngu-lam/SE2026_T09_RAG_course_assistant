from app import background_worker


def test_notifications_only_does_not_dispatch_credential_emails(monkeypatch):
    calls = {"notifications": 0, "credentials": 0}
    monkeypatch.setattr(
        background_worker,
        "drain_outbox",
        lambda *, batch_size: calls.__setitem__("notifications", calls["notifications"] + 1) or 1,
    )
    monkeypatch.setattr(
        background_worker,
        "drain_pending_deliveries",
        lambda *, batch_size: calls.__setitem__("credentials", calls["credentials"] + 1) or {},
    )

    result = background_worker.run_batch(10, include_credentials=False)

    assert result["notification_events"] == 1
    assert result["credential_attempted"] == 0
    assert calls == {"notifications": 1, "credentials": 0}


def test_background_worker_cli_selects_notifications_only_and_one_shot(monkeypatch):
    calls = []
    monkeypatch.setattr(
        background_worker,
        "run_batch",
        lambda size, **kwargs: (
            calls.append((size, kwargs))
            or {
                "notification_events": 0,
                "credential_attempted": 0,
                "credential_delivered": 0,
                "credential_pending": 0,
                "credential_cancelled": 0,
                "credential_needs_reissue": 0,
            }
        ),
    )

    assert background_worker.main(["--once", "--notifications-only"]) == 0
    assert calls == [(100, {"include_credentials": False})]
