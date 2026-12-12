from datetime import UTC, datetime
from uuid import uuid4

import pytest

from notification_service.config import Settings
from notification_service.contracts import EventEnvelope
from notification_service.core_clients import CoreIdentityUnavailable, InternalServiceRejected
from notification_service.resolver import (
    RecipientResolutionRejected,
    RecipientResolutionUnavailable,
    RecipientResolver,
)


class _UnavailableClient:
    def __init__(self, error):
        self.error = error

    def post(self, *_args, **_kwargs):
        raise self.error

    def close(self):
        pass


def _core_event():
    return EventEnvelope(
        event_id=uuid4(),
        event_type="CLASS_STATUS_CHANGED",
        event_version=2,
        source="core",
        occurred_at=datetime.now(UTC),
        request_id=uuid4(),
        payload={"class_id": str(uuid4()), "version": 1, "status": "ARCHIVED"},
    )


def test_core_dependency_unavailable_remains_retryable():
    client = _UnavailableClient(CoreIdentityUnavailable("offline"))
    resolver = RecipientResolver(
        Settings(environment="testing"), core_client=client, learning_client=client
    )

    with pytest.raises(RecipientResolutionUnavailable):
        resolver.resolve(_core_event())


def test_core_resolver_rejection_is_not_treated_as_dependency_outage():
    client = _UnavailableClient(InternalServiceRejected("forbidden"))
    resolver = RecipientResolver(
        Settings(environment="testing"), core_client=client, learning_client=client
    )

    with pytest.raises(RecipientResolutionRejected):
        resolver.resolve(_core_event())
