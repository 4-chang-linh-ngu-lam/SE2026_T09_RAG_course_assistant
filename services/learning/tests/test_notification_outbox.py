from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from learning_service.config import Settings
from learning_service.db import Base
from learning_service.models import OutboxEvent
from learning_service.notification_client import (
    NotificationDeliveryError,
    NotificationEventClient,
    NotificationEventRejected,
)
from learning_service.workers import dispatch_outbox_once


@pytest.fixture
def session_factory(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'learning-outbox.sqlite'}",
        execution_options={"schema_translate_map": {"learning": None}},
    )
    Base.metadata.create_all(engine)
    yield sessionmaker(engine, expire_on_commit=False)
    engine.dispose()


def add_event(factory, *, event_id=None):
    event = OutboxEvent(
        event_id=event_id or uuid4(),
        event_type="learning.assignment_published",
        payload={"classroom_id": str(uuid4()), "assignment_id": str(uuid4())},
        status="PENDING",
        next_action_at=datetime.now(UTC),
        attempts=0,
    )
    with factory() as session, session.begin():
        session.add(event)
    return event.event_id, event.payload


def test_outbox_wakeup_after_commit_even_if_flushed_early(session_factory, monkeypatch):
    from learning_service.config import settings
    from learning_service.db import transaction

    monkeypatch.setattr(settings, "cloud_tasks_dispatch_enabled", True)
    calls = []

    def wake(kind, row_id):
        with session_factory() as other:
            assert other.get(OutboxEvent, row_id) is not None
        calls.append((kind, row_id))

    monkeypatch.setattr("learning_service.task_dispatch.dispatch_learning", wake)
    event = OutboxEvent(event_id=uuid4(), event_type="test", payload={}, status="PENDING")
    with session_factory() as session, transaction(session):
        session.add(event)
        session.flush()
        assert not calls
    assert calls == [("outbox", event.id)]


def test_outbox_rollback_does_not_wake_worker(session_factory, monkeypatch):
    from learning_service.config import settings
    from learning_service.db import transaction

    monkeypatch.setattr(settings, "cloud_tasks_dispatch_enabled", True)
    calls = []
    monkeypatch.setattr(
        "learning_service.task_dispatch.dispatch_learning", lambda *args: calls.append(args)
    )
    with session_factory() as session, pytest.raises(RuntimeError), transaction(session):
        session.add(OutboxEvent(event_id=uuid4(), event_type="test", payload={}))
        session.flush()
        raise RuntimeError("abort")
    assert not calls


def test_learning_reconciliation_refuses_when_dispatch_is_paused(session_factory, monkeypatch):
    from learning_service.config import settings
    from learning_service.task_dispatch import reconcile_due_learning

    monkeypatch.setattr(settings, "cloud_tasks_dispatch_enabled", False)
    with session_factory() as session, pytest.raises(RuntimeError, match="disabled"):
        reconcile_due_learning(session, attempt=1)


def test_attempt_deadline_wakeup_is_scheduled_after_commit(session_factory, monkeypatch):
    from learning_service.config import settings
    from learning_service.db import transaction
    from learning_service.models import Attempt

    monkeypatch.setattr(settings, "cloud_tasks_dispatch_enabled", True)
    calls = []
    deadline = datetime.now(UTC) + timedelta(hours=1)

    def wake(kind, row_id, *, schedule_time=None):
        with session_factory() as independent:
            assert independent.get(Attempt, row_id) is not None
        calls.append((kind, row_id, schedule_time))

    monkeypatch.setattr("learning_service.task_dispatch.dispatch_learning", wake)
    row = Attempt(
        user_id=uuid4(), assessment_version_id=uuid4(), idempotency_key=str(uuid4()),
        status="IN_PROGRESS", started_at=datetime.now(UTC), expires_at=deadline,
        question_order=[], option_order={},
    )
    with session_factory() as session, transaction(session):
        session.add(row)
        session.flush()
        assert not calls
    assert calls == [("deadline", row.id, deadline)]


def test_reconciliation_wakes_only_expired_attempts(session_factory, monkeypatch):
    from learning_service import task_dispatch
    from learning_service.models import Attempt

    def make_attempt(deadline):
        return Attempt(
            user_id=uuid4(), assessment_version_id=uuid4(), idempotency_key=str(uuid4()),
            status="IN_PROGRESS", started_at=datetime.now(UTC), expires_at=deadline,
            question_order=[], option_order={},
        )

    expired = make_attempt(datetime.now(UTC) - timedelta(hours=1))
    future = make_attempt(datetime.now(UTC) + timedelta(hours=1))
    with session_factory.begin() as session:
        session.add_all([expired, future])
    calls = []
    monkeypatch.setattr(task_dispatch.settings, "cloud_tasks_dispatch_enabled", True)
    monkeypatch.setattr(
        task_dispatch, "dispatch_learning",
        lambda kind, row_id, *, attempt: calls.append((kind, row_id, attempt)),
    )
    with session_factory() as session:
        assert task_dispatch.reconcile_due_learning(session, attempt=3) == (1, 0)
    assert calls == [("deadline", expired.id, 3)]


def test_learning_notification_client_preserves_event_id_and_envelope_on_retry():
    event_id, classroom_id, assignment_id = uuid4(), uuid4(), uuid4()
    occurred_at = datetime.now(UTC)
    captured = []

    def handle(request):
        captured.append((request.url.path, request.headers, request.content))
        return httpx.Response(
            202,
            headers={"X-Correlation-ID": str(event_id)},
            json={"event_id": str(event_id), "accepted": True},
        )

    client = NotificationEventClient(
        Settings(environment="testing"),
        client=httpx.Client(transport=httpx.MockTransport(handle)),
        token_issuer=lambda *_args, **_kwargs: "learning-token",
    )
    payload = {"classroom_id": str(classroom_id), "assignment_id": str(assignment_id)}
    event_type = "learning.assignment_published"

    client.dispatch(event_type, str(event_id), payload, occurred_at)
    client.dispatch(event_type, str(event_id), payload, occurred_at)

    assert len(captured) == 2
    assert [request[0] for request in captured] == ["/internal/v1/events"] * 2
    assert all(request[1]["Authorization"] == "Bearer learning-token" for request in captured)
    assert captured[0][2] == captured[1][2]


def test_learning_notification_client_keeps_dependency_outage_retryable():
    client = NotificationEventClient(
        Settings(environment="testing"),
        client=httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(503))),
        token_issuer=lambda *_args, **_kwargs: "learning-token",
    )
    with pytest.raises(NotificationDeliveryError):
        client.dispatch("learning.assignment_published", str(uuid4()), {}, datetime.now(UTC))


def test_learning_notification_client_honors_retry_after_for_rate_limit():
    client = NotificationEventClient(
        Settings(environment="testing"),
        client=httpx.Client(
            transport=httpx.MockTransport(
                lambda _: httpx.Response(429, headers={"Retry-After": "20"})
            )
        ),
        token_issuer=lambda *_args, **_kwargs: "learning-token",
    )
    with pytest.raises(NotificationDeliveryError) as error:
        client.dispatch("learning.assignment_published", str(uuid4()), {}, datetime.now(UTC))
    assert error.value.retry_after_seconds == 20


def test_learning_notification_client_surfaces_conflicting_event_payload():
    client = NotificationEventClient(
        Settings(environment="testing"),
        client=httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(409))),
        token_issuer=lambda *_args, **_kwargs: "learning-token",
    )
    with pytest.raises(NotificationEventRejected):
        client.dispatch("learning.assignment_published", str(uuid4()), {}, datetime.now(UTC))


def test_outbox_retries_unavailable_delivery_with_same_event_identity(session_factory):
    event_id, payload = add_event(session_factory)
    now = datetime.now(UTC)
    calls = []

    def unavailable(event_type, delivered_id, body, occurred_at):
        calls.append((event_type, delivered_id, body, occurred_at))
        raise NotificationDeliveryError("offline")

    with session_factory() as session:
        assert dispatch_outbox_once(session, unavailable, now=now)
    with session_factory() as session:
        event = session.scalar(select(OutboxEvent).where(OutboxEvent.event_id == event_id))
        assert event.status == "PENDING"
        assert event.attempts == 1
        retry_at = event.next_action_at
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)
        assert now < retry_at <= now + timedelta(seconds=1)

    delivered = []
    with session_factory() as session:
        assert dispatch_outbox_once(
            session,
            lambda kind, identity, body, occurred: delivered.append(
                (kind, identity, body, occurred)
            ),
            now=retry_at + timedelta(seconds=1),
        )
    assert calls[0][1] == str(event_id)
    assert delivered[0][1] == str(event_id)
    assert calls[0][2] == payload == delivered[0][2]
    with session_factory() as session:
        event = session.scalar(select(OutboxEvent).where(OutboxEvent.event_id == event_id))
        assert event.status == "DELIVERED"
