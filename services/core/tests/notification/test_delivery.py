import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.dialects import postgresql

from app.common.config import Settings
from app.modules.notification.delivery import (
    NotificationDeliveryRejected,
    NotificationDeliveryUnavailable,
    NotificationEventClient,
    _claim,
    _hold_delivery,
)


def _event():
    event_id = str(uuid4())
    return {
        "event_id": event_id,
        "event_type": "CLASS_STATUS_CHANGED",
        "event_version": 2,
        "source": "core",
        "occurred_at": datetime.now(UTC).isoformat(),
        "request_id": event_id,
        "payload": {"class_id": str(uuid4()), "version": 4, "status": "ARCHIVED"},
    }


def _settings():
    return Settings(_env_file=None, notification_api_url="http://notification:8300")


def test_core_publisher_sends_stable_envelope_and_accepts_only_durable_202():
    event = _event()
    captured = {}

    def handle(request):
        captured["path"] = request.url.path
        captured["body"] = json.loads(request.content)
        captured["authorization"] = request.headers["Authorization"]
        return httpx.Response(
            202,
            headers={"X-Correlation-ID": event["event_id"]},
            json={"event_id": event["event_id"], "accepted": True},
        )

    client = NotificationEventClient(
        _settings(),
        client=httpx.Client(transport=httpx.MockTransport(handle)),
        token_issuer=lambda **_: "service-token",
    )

    client.publish(event)

    assert captured["path"] == "/internal/v1/events"
    assert captured["body"] == event
    assert captured["authorization"] == "Bearer service-token"


@pytest.mark.parametrize("status", [400, 409, 422])
def test_core_publisher_holds_confirmed_event_rejection(status):
    event = _event()
    client = NotificationEventClient(
        _settings(),
        client=httpx.Client(transport=httpx.MockTransport(lambda _request: httpx.Response(status))),
        token_issuer=lambda **_: "service-token",
    )

    with pytest.raises(NotificationDeliveryRejected):
        client.publish(event)


def test_core_publisher_retries_unavailable_or_unverified_acknowledgement():
    event = _event()
    client = NotificationEventClient(
        _settings(),
        client=httpx.Client(transport=httpx.MockTransport(lambda _request: httpx.Response(503))),
        token_issuer=lambda **_: "service-token",
    )

    with pytest.raises(NotificationDeliveryUnavailable):
        client.publish(event)


def test_core_publisher_honors_bounded_retry_after():
    event = _event()
    client = NotificationEventClient(
        _settings(),
        client=httpx.Client(
            transport=httpx.MockTransport(
                lambda _request: httpx.Response(429, headers={"Retry-After": "45"})
            )
        ),
        token_issuer=lambda **_: "service-token",
    )
    with pytest.raises(NotificationDeliveryUnavailable) as error:
        client.publish(event)
    assert error.value.retry_after_seconds == 45


class _Session:
    def __init__(self, event):
        self.event = event
        self.statements = []
        self.commits = 0

    def scalar(self, statement):
        self.statements.append(statement)
        return self.event

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _SessionFactory:
    def __init__(self, event):
        self.session = _Session(event)

    def __call__(self):
        return self.session


def test_core_outbox_claim_uses_attempt_generation_and_durable_hold_marker():
    now = datetime.now(UTC)
    event = SimpleNamespace(
        id=uuid4(),
        event_type="CLASS_STATUS_CHANGED",
        aggregate_id=str(uuid4()),
        payload_json={"class_id": str(uuid4()), "version": 1},
        schema_version=2,
        aggregate_version=1,
        created_at=now,
        available_at=now,
        attempts=0,
        published_at=None,
        last_error_code=None,
    )
    factory = _SessionFactory(event)
    with factory() as session:
        claim = _claim(session, now, now + timedelta(seconds=30))

    generation, envelope = claim
    query = factory.session.statements[0].compile(dialect=postgresql.dialect())
    assert "IS DISTINCT FROM" in str(query)
    assert "NOTIFICATION_RECONCILIATION_REQUIRED" in query.params.values()
    assert generation == 1
    assert event.attempts == generation
    assert event.available_at == now + timedelta(seconds=30)
    assert envelope["event_id"] == str(event.id)

    _hold_delivery(factory, event.id, generation, reason="HTTP_409")
    assert event.last_error_code == "NOTIFICATION_RECONCILIATION_REQUIRED"
