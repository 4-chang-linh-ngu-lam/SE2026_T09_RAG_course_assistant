from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from notification_service.contracts import EventEnvelope
from notification_service.internal_api import accept_event
from notification_service.models import EventInbox, NotificationJob


def make_core_event(*, event_id=None, status="ACTIVE"):
    return EventEnvelope(
        event_id=event_id or uuid4(),
        event_type="CLASS_STATUS_CHANGED",
        event_version=2,
        source="core",
        occurred_at=datetime.now(UTC),
        request_id=uuid4(),
        payload={
            "class_id": str(uuid4()),
            "recipient_ids": [str(uuid4())],
            "version": 1,
            "status": status,
        },
    )


def send(session, event, source="core", trace_header=None):
    return accept_event(
        event,
        SimpleNamespace(service_id=source),
        session,
        trace_header=trace_header,
    )


def test_event_and_job_are_committed_atomically_before_ack(session_factory):
    event = make_core_event()
    with session_factory() as session:
        accepted = send(session, event)
        assert accepted.event_id == event.event_id
        assert session.scalar(select(func.count()).select_from(EventInbox)) == 1
        assert session.scalar(select(func.count()).select_from(NotificationJob)) == 1
        job = session.scalar(
            select(NotificationJob).where(NotificationJob.event_id == event.event_id)
        )
        assert job.status == "PENDING"


def test_replay_is_idempotent_and_conflicting_payload_is_409(session_factory):
    event = make_core_event()
    with session_factory() as session:
        send(session, event)
        send(session, event)
        assert session.scalar(select(func.count()).select_from(EventInbox)) == 1
        assert session.scalar(select(func.count()).select_from(NotificationJob)) == 1

        conflict = make_core_event(event_id=event.event_id, status="ARCHIVED")
        with pytest.raises(HTTPException) as error:
            send(session, conflict)
        assert error.value.status_code == 409


def test_source_identity_must_match_event_source(session_factory):
    with session_factory() as session, pytest.raises(HTTPException) as error:
        send(session, make_core_event(), source="learning")
    assert error.value.status_code == 403


def test_unaccepted_event_type_is_rejected_before_persistence(session_factory):
    event = make_core_event().model_copy(update={"event_type": "core.unsupported"})
    with session_factory() as session:
        with pytest.raises(HTTPException) as error:
            send(session, event)
        assert error.value.status_code == 422
        assert session.scalar(select(func.count()).select_from(EventInbox)) == 0


def test_database_commit_failure_never_returns_durable_acceptance():
    from unittest.mock import MagicMock

    session = MagicMock()
    session.scalar.return_value = None
    session.commit.side_effect = SQLAlchemyError("database unavailable")
    with pytest.raises(HTTPException) as error:
        send(session, make_core_event())
    assert error.value.status_code == 503
    session.rollback.assert_called_once()


def test_dispatch_runs_after_commit_and_failure_preserves_job(
    session_factory, monkeypatch, caplog
):
    from lumi_service_auth.cloud_tasks import TaskDispatchError

    event = make_core_event()
    attempts = []

    def failed_dispatch(event_id):
        with session_factory() as independent:
            assert independent.get(EventInbox, event_id) is not None
            assert independent.scalar(
                select(NotificationJob.id).where(NotificationJob.event_id == event_id)
            ) is not None
        attempts.append(event_id)
        raise TaskDispatchError("unconfirmed") from RuntimeError("sensitive provider detail")

    monkeypatch.setattr("notification_service.internal_api.dispatch_notification", failed_dispatch)
    with session_factory() as session, pytest.raises(HTTPException) as error:
        send(
            session,
            event,
            trace_header="6c9a8bff89d70331a79d1f6f3beabb2e/42;o=1",
        )
    assert error.value.status_code == 503
    assert attempts == [event.event_id]
    assert str(event.event_id) in caplog.text
    assert str(event.request_id) in caplog.text
    assert "trace_id=6c9a8bff89d70331a79d1f6f3beabb2e" in caplog.text
    assert "RuntimeError" in caplog.text
    assert "sensitive provider detail" not in caplog.text
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(NotificationJob)) == 1


def test_bounded_reconciliation_wakes_durable_pending_job(session_factory, monkeypatch):
    from notification_service import task_dispatch

    event = make_core_event()
    with session_factory() as session:
        send(session, event)
    attempts = []
    monkeypatch.setattr(task_dispatch.settings, "cloud_tasks_dispatch_enabled", True)
    monkeypatch.setattr(
        task_dispatch,
        "dispatch_notification",
        lambda event_id, *, attempt: attempts.append((event_id, attempt)),
    )
    with session_factory() as session:
        assert task_dispatch.reconcile_due_notifications(session, attempt=4, limit=1) == (1, 0)
    assert attempts == [(event.event_id, 4)]


def test_reconciliation_refuses_when_dispatch_paused(session_factory, monkeypatch):
    from notification_service import task_dispatch

    monkeypatch.setattr(task_dispatch.settings, "cloud_tasks_dispatch_enabled", False)
    with session_factory() as session, pytest.raises(RuntimeError, match="disabled"):
        task_dispatch.reconcile_due_notifications(session, attempt=1)


def test_reconciliation_keeps_failed_enqueue_pending(session_factory, monkeypatch):
    from lumi_service_auth.cloud_tasks import TaskDispatchError

    from notification_service import task_dispatch

    event = make_core_event()
    with session_factory() as session:
        send(session, event)
    monkeypatch.setattr(task_dispatch.settings, "cloud_tasks_dispatch_enabled", True)

    def fail(event_id, *, attempt):
        raise TaskDispatchError("ambiguous")

    monkeypatch.setattr(task_dispatch, "dispatch_notification", fail)
    with session_factory() as session:
        assert task_dispatch.reconcile_due_notifications(session, attempt=7) == (0, 1)
    with session_factory() as session:
        job = session.scalar(select(NotificationJob).where(NotificationJob.event_id == event.event_id))
        assert job.status == "PENDING"


def test_replay_of_completed_or_leased_job_skips_redispatch(session_factory, monkeypatch):
    from datetime import timedelta

    from lumi_service_auth.cloud_tasks import TaskDispatchError

    for status, lease_delta in [
        ("COMPLETED", None),
        ("FAILED", None),
        ("PROCESSING", timedelta(minutes=5)),
    ]:
        event = make_core_event()
        with session_factory() as session:
            send(session, event)
            job = session.scalar(
                select(NotificationJob).where(NotificationJob.event_id == event.event_id)
            )
            job.status = status
            if lease_delta is not None:
                job.lease_until = datetime.now(UTC) + lease_delta
            session.commit()

        calls: list = []

        def fail_if_dispatched(event_id, recorded=calls):
            recorded.append(event_id)
            raise TaskDispatchError("AlreadyExists")

        with monkeypatch.context() as patched:
            patched.setattr(
                "notification_service.internal_api.dispatch_notification", fail_if_dispatched
            )
            with session_factory() as session:
                accepted = send(session, event)
                assert accepted.event_id == event.event_id
        assert calls == []


def test_replay_of_expired_processing_job_still_dispatches(session_factory, monkeypatch):
    from datetime import timedelta

    event = make_core_event()
    with session_factory() as session:
        send(session, event)
        job = session.scalar(
            select(NotificationJob).where(NotificationJob.event_id == event.event_id)
        )
        job.status = "PROCESSING"
        job.lease_until = datetime.now(UTC) - timedelta(minutes=1)
        session.commit()

    calls = []
    monkeypatch.setattr(
        "notification_service.internal_api.dispatch_notification",
        lambda event_id: calls.append(event_id),
    )
    with session_factory() as session:
        accepted = send(session, event)
        assert accepted.event_id == event.event_id
    assert calls == [event.event_id]


def test_missing_service_token_is_rejected_by_internal_route():
    from fastapi.testclient import TestClient

    from notification_service.main import app

    with TestClient(app) as client:
        response = client.post(
            "/internal/v1/events", json=make_core_event().model_dump(mode="json")
        )
    assert response.status_code == 401
