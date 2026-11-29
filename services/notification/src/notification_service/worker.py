import random
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from notification_service.config import Settings, settings
from notification_service.contracts import EventEnvelope
from notification_service.db import transaction
from notification_service.models import (
    EventInbox,
    Notification,
    NotificationJob,
    NotificationPreference,
)
from notification_service.resolver import (
    RecipientResolutionRejected,
    RecipientResolutionUnavailable,
    RecipientResolver,
)
from notification_service.templates import render_notification


class NotificationWorker:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        configuration: Settings = settings,
        *,
        resolver: RecipientResolver | None = None,
        random_uniform: Callable[[float, float], float] = random.uniform,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self.session_factory = session_factory
        self.configuration = configuration
        self.resolver = resolver or RecipientResolver(configuration)
        self._random_uniform = random_uniform
        self._monotonic = monotonic
        self._failures: deque[float] = deque()
        self._circuit_open_until = 0.0

    def execute_once(self, *, now: datetime | None = None) -> bool:
        now = now or datetime.now(UTC)
        if self._monotonic() < self._circuit_open_until:
            return False
        lease_token = uuid4()
        with self.session_factory() as session, transaction(session):
            job = session.scalar(
                select(NotificationJob)
                .where(
                    or_(
                        and_(
                            NotificationJob.status == "PENDING",
                            NotificationJob.next_action_at <= now,
                        ),
                        and_(
                            NotificationJob.status == "PROCESSING",
                            or_(
                                NotificationJob.lease_until.is_(None),
                                NotificationJob.lease_until <= now,
                            ),
                        ),
                    )
                )
                .order_by(NotificationJob.next_action_at, NotificationJob.event_id)
                .with_for_update(skip_locked=True)
                .limit(1)
            )
            if job is None:
                return False
            inbox = session.scalar(
                select(EventInbox).where(EventInbox.id == job.event_id).with_for_update()
            )
            if inbox is None:
                job.status = "FAILED"
                job.error_code = "INBOX_EVENT_MISSING"
                return True
            job.status = "PROCESSING"
            job.attempt_count += 1
            job.lease_token = lease_token
            job.lease_until = now + timedelta(seconds=self.configuration.worker_lease_seconds)
            job.next_action_at = job.lease_until
            inbox.status = "PROCESSING"
            event = EventEnvelope(
                event_id=inbox.id,
                event_type=inbox.event_type,
                event_version=inbox.event_version,
                source=inbox.source,
                occurred_at=(
                    inbox.occurred_at
                    if inbox.occurred_at.tzinfo is not None
                    else inbox.occurred_at.replace(tzinfo=UTC)
                ),
                request_id=inbox.request_id,
                payload=inbox.payload,
            )

        try:
            resolved = self.resolver.resolve(event)
            rendered = render_notification(event, resolved)
        except RecipientResolutionRejected:
            self._record_success()
            self._finish_failure(event.event_id, lease_token, "RECIPIENT_RESOLUTION_REJECTED")
            return True
        except (RecipientResolutionUnavailable, ValidationError, ValueError):
            self._record_failure()
            self._retry(event.event_id, lease_token, now, "RECIPIENT_RESOLUTION_UNAVAILABLE")
            return True
        self._record_success()

        with self.session_factory() as session, transaction(session):
            current = session.scalar(
                select(NotificationJob)
                .where(
                    NotificationJob.event_id == event.event_id,
                    NotificationJob.status == "PROCESSING",
                    NotificationJob.lease_token == lease_token,
                )
                .with_for_update()
            )
            if current is None:
                return True
            inbox = session.scalar(
                select(EventInbox).where(EventInbox.id == event.event_id).with_for_update()
            )
            if inbox is None:
                current.status = "FAILED"
                current.error_code = "INBOX_EVENT_MISSING"
                current.lease_token = None
                current.lease_until = None
                return True
            disabled = (
                set(
                    session.scalars(
                        select(NotificationPreference.user_id).where(
                            NotificationPreference.user_id.in_(resolved.recipients),
                            NotificationPreference.event_type == event.event_type,
                            NotificationPreference.enabled.is_(False),
                        )
                    )
                )
                if resolved.recipients
                else set()
            )
            for recipient_id in resolved.recipients:
                if recipient_id in disabled:
                    continue
                notification = Notification(
                    recipient_id=recipient_id,
                    event_id=event.event_id,
                    event_type=event.event_type,
                    title=rendered["title"],
                    body=rendered["body"],
                    resource_type=rendered["resource_type"],
                    resource_id=rendered["resource_id"],
                )
                try:
                    with session.begin_nested():
                        session.add(notification)
                        session.flush()
                except IntegrityError:
                    # Same event/recipient can be replayed after a worker restart.
                    continue
            current.status = "COMPLETED"
            current.error_code = None
            current.completed_at = datetime.now(UTC)
            current.lease_token = None
            current.lease_until = None
            inbox.status = "COMPLETED"
        return True

    def _retry(self, event_id: UUID, lease: UUID, now: datetime, error_code: str) -> None:
        with self.session_factory() as session, transaction(session):
            job = session.scalar(
                select(NotificationJob)
                .where(
                    NotificationJob.event_id == event_id,
                    NotificationJob.status == "PROCESSING",
                    NotificationJob.lease_token == lease,
                )
                .with_for_update()
            )
            if job is None:
                return
            job.status = "PENDING"
            job.error_code = error_code
            maximum = self.configuration.worker_backoff_max_seconds
            base = self.configuration.worker_backoff_min_seconds
            exponent = min(max(job.attempt_count - 1, 0), maximum.bit_length())
            cap = min(base * (2**exponent), maximum)
            delay = self._random_uniform(max(0.5, cap / 2), float(cap))
            job.next_action_at = now + timedelta(seconds=delay)
            job.lease_token = None
            job.lease_until = None
            inbox = session.get(EventInbox, event_id, with_for_update=True)
            if inbox is not None:
                inbox.status = "RECEIVED"

    def _finish_failure(self, event_id: UUID, lease: UUID, error_code: str) -> None:
        with self.session_factory() as session, transaction(session):
            job = session.scalar(
                select(NotificationJob)
                .where(
                    NotificationJob.event_id == event_id,
                    NotificationJob.status == "PROCESSING",
                    NotificationJob.lease_token == lease,
                )
                .with_for_update()
            )
            if job is None:
                return
            job.status = "FAILED"
            job.error_code = error_code
            job.lease_token = None
            job.lease_until = None
            inbox = session.get(EventInbox, event_id, with_for_update=True)
            if inbox is not None:
                inbox.status = "FAILED"

    def _record_failure(self) -> None:
        now = self._monotonic()
        self._failures.append(now)
        while (
            self._failures
            and self._failures[0] < now - self.configuration.worker_circuit_window_seconds
        ):
            self._failures.popleft()
        if len(self._failures) >= self.configuration.worker_circuit_failure_threshold:
            self._circuit_open_until = now + self.configuration.worker_circuit_cooldown_seconds

    def _record_success(self) -> None:
        self._failures.clear()
        self._circuit_open_until = 0.0

    def close(self) -> None:
        self.resolver.close()
