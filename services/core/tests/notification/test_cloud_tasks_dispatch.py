from unittest.mock import MagicMock

import pytest
from lumi_service_auth.cloud_tasks import TaskDispatchError

from app.common.config import settings
from app.common.db import transaction
from app.common.outbox import record_outbox_event
from app.common.task_dispatch import reconcile_core_outbox


def _session():
    session = MagicMock()
    session.info = {}
    return session


def test_dispatch_occurs_after_commit(monkeypatch):
    monkeypatch.setattr(settings, "core_cloud_tasks_dispatch_enabled", True)
    session = _session()
    seen = []

    def wake(event_id):
        session.commit.assert_called_once()
        seen.append(event_id)

    monkeypatch.setattr("app.common.task_dispatch.dispatch_core_outbox", wake)
    with transaction(session):
        event = record_outbox_event(
            session, event_type="TEST", aggregate_id="1", payload_json={}
        )
        assert not seen
    assert seen == [event.id]


def test_failed_wake_does_not_fail_committed_business_transaction(monkeypatch):
    monkeypatch.setattr(settings, "core_cloud_tasks_dispatch_enabled", True)
    session = _session()

    def fail(_event_id):
        raise TaskDispatchError("unknown")

    monkeypatch.setattr("app.common.task_dispatch.dispatch_core_outbox", fail)
    with transaction(session):
        record_outbox_event(session, event_type="TEST", aggregate_id="1", payload_json={})
    session.commit.assert_called_once()
    session.rollback.assert_not_called()


def test_rollback_never_wakes_worker(monkeypatch):
    monkeypatch.setattr(settings, "core_cloud_tasks_dispatch_enabled", True)
    session = _session()
    wake = MagicMock()
    monkeypatch.setattr("app.common.task_dispatch.dispatch_core_outbox", wake)
    with pytest.raises(RuntimeError), transaction(session):
        record_outbox_event(session, event_type="TEST", aggregate_id="1", payload_json={})
        raise RuntimeError("abort")
    session.rollback.assert_called_once()
    assert not session.info
    wake.assert_not_called()


def test_reconciliation_fails_closed_when_dispatch_paused(monkeypatch):
    monkeypatch.setattr(settings, "core_cloud_tasks_dispatch_enabled", False)
    with pytest.raises(RuntimeError, match="disabled"):
        reconcile_core_outbox(_session(), attempt=1)


def test_reconciliation_keeps_unconfirmed_rows_for_later_retry(monkeypatch):
    from uuid import uuid4

    monkeypatch.setattr(settings, "core_cloud_tasks_dispatch_enabled", True)
    event_id = uuid4()
    session = _session()
    session.scalars.return_value.all.return_value = [event_id]

    def fail(_event_id, *, attempt):
        assert attempt == 12
        raise TaskDispatchError("unknown")

    monkeypatch.setattr("app.common.task_dispatch.dispatch_core_outbox", fail)
    assert reconcile_core_outbox(session, attempt=12, limit=1) == (0, 1)
    session.commit.assert_not_called()
