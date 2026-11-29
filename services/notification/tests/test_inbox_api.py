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


def send(session, event, source="core"):
    return accept_event(event, SimpleNamespace(service_id=source), session)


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


def test_missing_service_token_is_rejected_by_internal_route():
    from fastapi.testclient import TestClient

    from notification_service.main import app

    with TestClient(app) as client:
        response = client.post(
            "/internal/v1/events", json=make_core_event().model_dump(mode="json")
        )
    assert response.status_code == 401
