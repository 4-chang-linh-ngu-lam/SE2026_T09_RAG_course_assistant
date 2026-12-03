"""Send Core's committed outbox events to Notification with stable identity and fencing."""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from lumi_service_auth import cloud_run_iam_auth
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.config import Settings, settings
from app.common.db import SessionLocal, transaction
from app.common.outbox import OutboxEvent
from app.common.service_jwt import ServiceJwtConfigurationError, issue_service_jwt

logger = logging.getLogger(__name__)
_RECONCILIATION_HOLD = "NOTIFICATION_RECONCILIATION_REQUIRED"


class NotificationDeliveryUnavailable(Exception):
    def __init__(self, message: str, *, retry_after_seconds: int | None = None):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class NotificationDeliveryRejected(Exception):
    pass


class NotificationEventClient:
    def __init__(
        self,
        configuration: Settings = settings,
        *,
        client: httpx.Client | None = None,
        token_issuer: Callable[..., str] = issue_service_jwt,
    ):
        self.configuration = configuration
        self.client = client
        self.token_issuer = token_issuer

    def publish(self, event: dict) -> None:
        origin = _notification_origin(self.configuration.notification_api_url)
        try:
            token = self.token_issuer(audience="notification", scopes={"notification:events:write"})
        except ServiceJwtConfigurationError:
            raise NotificationDeliveryUnavailable("Core Service JWT is not configured") from None
        correlation_id = event["event_id"]
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Correlation-ID": correlation_id,
            "X-Request-ID": correlation_id,
        }
        timeout = httpx.Timeout(self.configuration.notification_timeout_seconds)
        try:
            if self.client is None:
                with httpx.Client(
                    timeout=timeout,
                    follow_redirects=False,
                    trust_env=False,
                    auth=cloud_run_iam_auth(
                        self.configuration.cloud_run_iam_auth_enabled,
                        [self.configuration.notification_api_url],
                    ),
                ) as client:
                    response = client.post(
                        f"{origin}/internal/v1/events", json=event, headers=headers
                    )
            else:
                response = self.client.post(
                    f"{origin}/internal/v1/events",
                    json=event,
                    headers=headers,
                    timeout=timeout,
                    follow_redirects=False,
                )
        except httpx.RequestError:
            raise NotificationDeliveryUnavailable("Notification service is unavailable") from None
        if response.status_code in {408, 425, 429}:
            raise NotificationDeliveryUnavailable(
                "Notification service is throttling delivery",
                retry_after_seconds=_retry_after_seconds(response.headers.get("Retry-After")),
            )
        if response.status_code == 409 or 400 <= response.status_code < 500:
            raise NotificationDeliveryRejected(f"HTTP_{response.status_code}")
        if (
            response.status_code != 202
            or response.headers.get("X-Correlation-ID") != correlation_id
        ):
            raise NotificationDeliveryUnavailable("Notification acknowledgement is unverified")
        try:
            accepted = response.json()
        except ValueError:
            raise NotificationDeliveryUnavailable(
                "Notification acknowledgement is invalid"
            ) from None
        if accepted != {"event_id": correlation_id, "accepted": True}:
            raise NotificationDeliveryUnavailable("Notification event acknowledgement mismatched")


def _notification_origin(value: str | None) -> str:
    try:
        parsed = urlsplit(value or "")
        port = parsed.port
    except ValueError:
        raise NotificationDeliveryUnavailable("Notification API URL is invalid") from None
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or (port is not None and not 1 <= port <= 65535)
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise NotificationDeliveryUnavailable("Notification API URL is invalid")
    return f"{parsed.scheme}://{parsed.netloc}"


def _envelope(event: OutboxEvent) -> dict:
    event_id = str(event.id)
    return {
        "event_id": event_id,
        "event_type": event.event_type,
        "event_version": event.schema_version,
        "source": "core",
        "occurred_at": event.created_at.isoformat(),
        "request_id": event_id,
        "payload": event.payload_json,
    }


def _claim(session: Session, now: datetime, lease_until: datetime):
    event = session.scalar(
        select(OutboxEvent)
        .where(
            OutboxEvent.published_at.is_(None),
            OutboxEvent.last_error_code.is_distinct_from(_RECONCILIATION_HOLD),
            OutboxEvent.available_at <= now,
        )
        .order_by(OutboxEvent.available_at, OutboxEvent.created_at, OutboxEvent.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if event is None:
        return None
    event.attempts += 1
    generation = event.attempts
    event.available_at = lease_until
    return generation, _envelope(event)


def drain_outbox(
    *,
    session_factory=SessionLocal,
    client: NotificationEventClient | None = None,
    configuration: Settings = settings,
    batch_size: int = 100,
) -> int:
    if not 1 <= batch_size <= 1000:
        raise ValueError("Outbox batch size must be between 1 and 1000")
    if configuration.notification_api_url is None:
        return 0
    client = client or NotificationEventClient(configuration)
    lease_seconds = max(15, int(configuration.notification_timeout_seconds) + 10)
    delivered = 0
    for _ in range(batch_size):
        now = datetime.now(UTC)
        with session_factory() as session, transaction(session):
            claimed = _claim(session, now, now + timedelta(seconds=lease_seconds))
        if claimed is None:
            break
        generation, envelope = claimed
        event_id = UUID(envelope["event_id"])
        try:
            client.publish(envelope)
        except NotificationDeliveryRejected as rejected:
            _hold_delivery(session_factory, event_id, generation, reason=str(rejected))
            logger.error("Core outbox event needs operator review event_id=%s", event_id)
            continue
        except NotificationDeliveryUnavailable as unavailable:
            _retry_delivery(
                session_factory,
                event_id,
                generation,
                now=datetime.now(UTC),
                maximum=configuration.notification_backoff_max_seconds,
                retry_after_seconds=unavailable.retry_after_seconds,
            )
            continue
        if _acknowledge_delivery(session_factory, event_id, generation, now=datetime.now(UTC)):
            delivered += 1
    return delivered


def _acknowledge_delivery(
    session_factory, event_id: UUID, generation: int, *, now: datetime
) -> bool:
    with session_factory() as session, transaction(session):
        event = session.scalar(
            select(OutboxEvent)
            .where(
                OutboxEvent.id == event_id,
                OutboxEvent.published_at.is_(None),
                OutboxEvent.attempts == generation,
            )
            .with_for_update()
        )
        if event is None:
            return False
        event.published_at = now
        event.last_error_code = None
        return True


def _retry_delivery(
    session_factory,
    event_id: UUID,
    generation: int,
    *,
    now: datetime,
    maximum: int,
    retry_after_seconds: int | None = None,
):
    with session_factory() as session, transaction(session):
        event = session.scalar(
            select(OutboxEvent)
            .where(
                OutboxEvent.id == event_id,
                OutboxEvent.published_at.is_(None),
                OutboxEvent.attempts == generation,
            )
            .with_for_update()
        )
        if event is None:
            return
        if retry_after_seconds is not None and retry_after_seconds > 0:
            delay = min(retry_after_seconds, maximum)
        else:
            exponent = min(max(event.attempts - 1, 0), maximum.bit_length())
            delay = min(2**exponent, maximum)
        event.available_at = now + timedelta(seconds=delay)
        event.last_error_code = "NOTIFICATION_UNAVAILABLE"


def _hold_delivery(session_factory, event_id: UUID, generation: int, *, reason: str):
    with session_factory() as session, transaction(session):
        event = session.scalar(
            select(OutboxEvent)
            .where(
                OutboxEvent.id == event_id,
                OutboxEvent.published_at.is_(None),
                OutboxEvent.attempts == generation,
            )
            .with_for_update()
        )
        if event is None:
            return
        event.last_error_code = _RECONCILIATION_HOLD


def _retry_after_seconds(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        seconds = int(value.strip())
    except (TypeError, ValueError):
        try:
            delay = (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return None
        seconds = int(delay)
    return seconds if seconds > 0 else None
