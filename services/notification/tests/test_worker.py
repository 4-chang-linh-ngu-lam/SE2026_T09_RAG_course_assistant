from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, select

from notification_service.config import Settings
from notification_service.contracts import EventEnvelope
from notification_service.models import EventInbox, Notification, NotificationJob
from notification_service.resolver import RecipientResolutionUnavailable, ResolvedNotification
from notification_service.worker import NotificationWorker


def add_job(factory):
    event_id, user_id, classroom_id, assignment_id = (uuid4() for _ in range(4))
    event = EventEnvelope(
        event_id=event_id,
        event_type="learning.assignment_published",
        event_version=1,
        source="learning",
        occurred_at=datetime.now(UTC),
        request_id=event_id,
        payload={"classroom_id": str(classroom_id), "assignment_id": str(assignment_id)},
    )
    with factory() as session, session.begin():
        session.add(
            EventInbox(
                id=event_id,
                source=event.source,
                event_type=event.event_type,
                event_version=event.event_version,
                occurred_at=event.occurred_at,
                request_id=event.request_id,
                payload=event.payload,
                payload_fingerprint="f" * 64,
                status="RECEIVED",
            )
        )
        session.add(NotificationJob(event_id=event_id, status="PENDING", attempt_count=0))
    return event, user_id, assignment_id


class _Resolver:
    def __init__(self, recipient_id):
        self.recipient_id = recipient_id
        self.fail = False
        self.calls = 0

    def resolve(self, event):
        self.calls += 1
        if self.fail:
            raise RecipientResolutionUnavailable("Core unavailable")
        return ResolvedNotification((self.recipient_id,), "assignment", uuid4())

    def close(self):
        pass


def test_worker_creates_one_in_app_notification_and_completes_job(session_factory):
    event, recipient_id, _ = add_job(session_factory)
    resolver = _Resolver(recipient_id)
    worker = NotificationWorker(
        session_factory,
        Settings(environment="testing", service_jwt_identity="notification"),
        resolver=resolver,
    )

    assert worker.execute_once()
    assert not worker.execute_once()
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Notification)) == 1
        job = session.scalar(
            select(NotificationJob).where(NotificationJob.event_id == event.event_id)
        )
        assert job.status == "COMPLETED"
        assert job.lease_token is None


def test_dependency_failure_retries_with_same_event_and_bounded_delay(session_factory):
    event, recipient_id, _ = add_job(session_factory)
    resolver = _Resolver(recipient_id)
    resolver.fail = True
    settings = Settings(
        environment="testing",
        service_jwt_identity="notification",
        worker_backoff_min_seconds=1,
        worker_backoff_max_seconds=3,
    )
    worker = NotificationWorker(session_factory, settings, resolver=resolver)
    now = datetime.now(UTC)

    assert worker.execute_once(now=now)
    with session_factory() as session:
        job = session.scalar(
            select(NotificationJob).where(NotificationJob.event_id == event.event_id)
        )
        assert job.status == "PENDING"
        assert job.error_code == "RECIPIENT_RESOLUTION_UNAVAILABLE"
        assert job.lease_token is None
        retry_at = job.next_action_at
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)
        assert now < retry_at <= now + timedelta(seconds=3)

    resolver.fail = False
    assert worker.execute_once(now=retry_at + timedelta(seconds=1))
    with session_factory() as session:
        assert session.scalar(select(func.count()).select_from(Notification)) == 1
        job = session.scalar(
            select(NotificationJob).where(NotificationJob.event_id == event.event_id)
        )
        assert job.status == "COMPLETED"


def test_new_worker_recovers_an_expired_processing_lease(session_factory):
    event, recipient_id, _ = add_job(session_factory)
    now = datetime.now(UTC)
    with session_factory() as session, session.begin():
        job = session.scalar(
            select(NotificationJob).where(NotificationJob.event_id == event.event_id)
        )
        inbox = session.get(EventInbox, event.event_id)
        job.status = "PROCESSING"
        job.lease_token = uuid4()
        job.lease_until = now - timedelta(seconds=1)
        job.next_action_at = job.lease_until
        inbox.status = "PROCESSING"
    resolver = _Resolver(recipient_id)
    worker_after_restart = NotificationWorker(
        session_factory,
        Settings(environment="testing", service_jwt_identity="notification"),
        resolver=resolver,
    )

    assert worker_after_restart.execute_once(now=now)
    with session_factory() as session:
        job = session.scalar(
            select(NotificationJob).where(NotificationJob.event_id == event.event_id)
        )
        assert job.status == "COMPLETED"
        assert job.attempt_count == 1
        assert session.scalar(select(func.count()).select_from(Notification)) == 1


def test_expired_worker_cannot_commit_after_a_newer_lease_fences_it(session_factory):
    event, recipient_id, _ = add_job(session_factory)
    lease_replacement = uuid4()

    class ReplacedLeaseResolver(_Resolver):
        def resolve(self, current_event):
            with session_factory() as session, session.begin():
                job = session.scalar(
                    select(NotificationJob)
                    .where(NotificationJob.event_id == current_event.event_id)
                    .with_for_update()
                )
                job.attempt_count += 1
                job.lease_token = lease_replacement
                job.lease_until = datetime.now(UTC) + timedelta(seconds=60)
            return super().resolve(current_event)

    worker = NotificationWorker(
        session_factory,
        Settings(environment="testing", service_jwt_identity="notification"),
        resolver=ReplacedLeaseResolver(recipient_id),
    )

    assert worker.execute_once()
    with session_factory() as session:
        job = session.scalar(
            select(NotificationJob).where(NotificationJob.event_id == event.event_id)
        )
        assert job.status == "PROCESSING"
        assert job.lease_token == lease_replacement
        assert session.scalar(select(func.count()).select_from(Notification)) == 0


def test_replay_cannot_resurrect_a_soft_deleted_notification(session_factory):
    event, recipient_id, resource_id = add_job(session_factory)
    deleted_at = datetime.now(UTC)
    with session_factory() as session, session.begin():
        session.add(
            Notification(
                recipient_id=recipient_id,
                event_id=event.event_id,
                event_type="learning.assignment_published",
                title="Bài tập mới",
                body="Giáo viên đã giao một bài tập mới.",
                resource_type="assignment",
                resource_id=resource_id,
                deleted_at=deleted_at,
                read_at=deleted_at,
            )
        )
    worker = NotificationWorker(
        session_factory,
        Settings(environment="testing", service_jwt_identity="notification"),
        resolver=_Resolver(recipient_id),
    )

    assert worker.execute_once()
    with session_factory() as session:
        rows = list(
            session.scalars(select(Notification).where(Notification.event_id == event.event_id))
        )
        assert len(rows) == 1
        assert rows[0].deleted_at is not None


def test_dependency_circuit_breaker_stops_claims_and_resumes_after_cooldown(session_factory):
    event, recipient_id, _ = add_job(session_factory)
    resolver = _Resolver(recipient_id)
    resolver.fail = True
    clock = [10.0]
    settings = Settings(
        environment="testing",
        service_jwt_identity="notification",
        worker_backoff_min_seconds=1,
        worker_backoff_max_seconds=4,
        worker_circuit_failure_threshold=2,
        worker_circuit_window_seconds=30,
        worker_circuit_cooldown_seconds=10,
    )
    worker = NotificationWorker(
        session_factory,
        settings,
        resolver=resolver,
        random_uniform=lambda low, _high: low,
        monotonic=lambda: clock[0],
    )
    now = datetime.now(UTC)
    assert worker.execute_once(now=now)
    with session_factory() as session:
        job = session.scalar(
            select(NotificationJob).where(NotificationJob.event_id == event.event_id)
        )
        retry_at = job.next_action_at
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=UTC)

    assert worker.execute_once(now=retry_at + timedelta(seconds=1))
    assert worker.execute_once(now=retry_at + timedelta(seconds=2)) is False
    assert resolver.calls == 2

    clock[0] += settings.worker_circuit_cooldown_seconds + 1
    resolver.fail = False
    assert worker.execute_once(now=retry_at + timedelta(seconds=20))
