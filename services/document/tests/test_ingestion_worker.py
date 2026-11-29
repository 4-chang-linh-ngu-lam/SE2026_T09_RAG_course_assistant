import asyncio
from datetime import UTC, datetime, timedelta
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy.dialects import postgresql

from document_service.ai_client import (
    AIIdempotencyConflict,
    AIJobResult,
    AIJobStatus,
    AIUnavailable,
    MockAIClient,
)
from document_service.config import Settings
from document_service.ingestion_worker import (
    ClaimedIngestion,
    IngestionWorker,
    RecoverableUpload,
    SqlAlchemyIngestionStore,
)
from document_service.storage.local import LocalFileStorage
from document_service.upload_security import MalwareDetected


class _Store:
    def __init__(self):
        self.job_id = uuid4()
        self.document_id = uuid4()
        self.version_id = uuid4()
        self.idempotency_key = f"document-ingestion:{self.version_id}:initial"
        self.ai_job_id = None
        self.error_code = None
        self.next_action_at = datetime.now(UTC)
        self.attempt = 0
        self.claim_calls = 0
        self.defer_calls = []
        self.hold_calls = []
        self.finished = []
        self.failed = []
        self.uploads = []
        self.recovered = []
        self.upload_failures = []

    def claim_next(self, now, lease_seconds):
        if self.error_code == "AI_IDEMPOTENCY_CONFLICT_REVIEW":
            return None
        self.claim_calls += 1
        self.attempt += 1
        return ClaimedIngestion(
            job_id=self.job_id,
            version_id=self.version_id,
            document_id=self.document_id,
            idempotency_key=self.idempotency_key,
            ai_job_id=self.ai_job_id,
            lease_token=uuid4(),
            attempt_number=self.attempt,
        )

    def defer(self, item, *, next_action_at, error_code, ai_job_id=None):
        self.ai_job_id = ai_job_id or self.ai_job_id
        self.error_code = error_code
        self.next_action_at = next_action_at
        self.defer_calls.append((next_action_at, error_code, ai_job_id))
        return True

    def hold_for_reconciliation(self, item, *, ai_job_id, now):
        if ai_job_id is not None:
            self.ai_job_id = ai_job_id
        self.error_code = "AI_IDEMPOTENCY_CONFLICT_REVIEW"
        self.hold_calls.append((item.idempotency_key, self.ai_job_id, now))
        return True

    def finish(self, item, result, *, now):
        self.finished.append((item, result))
        return True

    def fail_confirmed(self, item, *, error_code, now, ai_job_id=None):
        self.failed.append((error_code, ai_job_id))
        return True

    def stale_uploads(self, cutoff, *, limit):
        return self.uploads[:limit]

    def recover_upload(self, upload, metadata):
        self.recovered.append((upload, metadata))
        return True

    def fail_recovered_upload(self, upload):
        self.upload_failures.append(upload)
        return True


class _ScheduledStore(_Store):
    def claim_next(self, now, lease_seconds):
        if now < self.next_action_at:
            return None
        return super().claim_next(now, lease_seconds)


def _settings(**updates):
    values = {
        "environment": "testing",
        "ai_mode": "mock",
        "worker_lease_seconds": 180,
        "worker_max_concurrency": 1,
        "worker_poll_min_seconds": 3,
        "worker_poll_max_seconds": 30,
        "worker_backoff_min_seconds": 5,
        "worker_backoff_max_seconds": 300,
        "worker_circuit_failure_threshold": 5,
        "worker_circuit_cooldown_seconds": 30,
        "_env_file": None,
    }
    values.update(updates)
    return Settings(**values)


def test_worker_recovers_a_lost_submit_response_with_same_idempotency_key():
    store = _Store()
    ai = MockAIClient()
    ai.drop_submit_response_once = True
    configuration = _settings()
    worker = IngestionWorker(store, ai, configuration, random_uniform=lambda low, _high: low)

    worker = IngestionWorker(store, ai, configuration, random_uniform=lambda low, _high: low)
    assert asyncio.run(worker.run_once()) is True
    assert store.failed == []
    assert store.ai_job_id is None
    assert store.defer_calls[0][1] == "AI_DEPENDENCY_UNAVAILABLE"

    worker = IngestionWorker(store, ai, configuration, random_uniform=lambda low, _high: low)
    assert asyncio.run(worker.run_once()) is True
    assert store.ai_job_id == f"mock-{store.job_id}"
    assert store.finished == []

    assert asyncio.run(worker.run_once()) is True
    assert len(store.finished) == 1
    assert store.finished[0][1].status == AIJobStatus.SUCCEEDED


def test_network_timeout_is_deferred_and_never_marks_job_failed():
    store = _Store()
    ai = MockAIClient()
    ai.submit_behaviors.append(AIUnavailable("timeout"))
    worker = IngestionWorker(store, ai, _settings(), random_uniform=lambda low, _high: low)

    asyncio.run(worker.run_once())
    assert store.failed == []
    assert store.defer_calls[0][1] == "AI_DEPENDENCY_UNAVAILABLE"
    assert store.defer_calls[0][0] > datetime.now(UTC)


class _CountingAIClient(MockAIClient):
    def __init__(self):
        super().__init__()
        self.submit_requests = []

    async def submit_ingestion(self, request):
        self.submit_requests.append(request)
        return await super().submit_ingestion(request)


class _FakeSession:
    def __init__(self, job=None):
        self.job = job
        self.statements = []
        self.commits = 0
        self.rollbacks = 0

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def scalar(self, statement):
        self.statements.append(statement)
        return self.job

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


class _FakeDatabase:
    def __init__(self, session):
        self.session = session

    def session_factory(self):
        return lambda: self.session


def test_sqlalchemy_claim_query_excludes_persisted_reconciliation_marker():
    session = _FakeSession()
    store = SqlAlchemyIngestionStore(_FakeDatabase(session))

    assert store.claim_next(datetime.now(UTC), lease_seconds=60) is None

    statement = session.statements[0].compile(dialect=postgresql.dialect())
    assert "IS DISTINCT FROM" in str(statement)
    assert "AI_IDEMPOTENCY_CONFLICT_REVIEW" in statement.params.values()


def test_sqlalchemy_hold_commits_marker_and_preserves_job_identities():
    now = datetime.now(UTC)
    original_schedule = now - timedelta(days=1)
    job = SimpleNamespace(
        id=uuid4(),
        version_id=uuid4(),
        document_id=uuid4(),
        idempotency_key="stable-idempotency-key",
        ai_job_id="remote-execution-17",
        status="PROCESSING",
        error_code=None,
        next_action_at=original_schedule,
        updated_at=now - timedelta(minutes=1),
        lease_token=uuid4(),
        lease_until=now + timedelta(minutes=1),
    )
    session = _FakeSession(job)
    store = SqlAlchemyIngestionStore(_FakeDatabase(session))
    item = ClaimedIngestion(
        job_id=job.id,
        version_id=job.version_id,
        document_id=job.document_id,
        idempotency_key=job.idempotency_key,
        ai_job_id=job.ai_job_id,
        lease_token=job.lease_token,
        attempt_number=2,
    )

    assert store.hold_for_reconciliation(item, ai_job_id=item.ai_job_id, now=now)

    assert job.status == "PROCESSING"
    assert job.error_code == "AI_IDEMPOTENCY_CONFLICT_REVIEW"
    assert job.idempotency_key == item.idempotency_key
    assert job.ai_job_id == item.ai_job_id
    assert job.next_action_at == original_schedule
    assert job.lease_token is None
    assert job.lease_until is None
    assert session.commits == 1


def test_ai_idempotency_conflict_enters_durable_hold_and_keeps_execution_identity():
    store = _Store()
    ai = _CountingAIClient()
    ai.submit_behaviors.append(AIIdempotencyConflict("payload conflict"))
    config = _settings()
    worker = IngestionWorker(store, ai, config)
    original_next_action_at = store.next_action_at

    asyncio.run(worker.run_once())
    assert store.failed == []
    assert store.defer_calls == []
    assert len(store.hold_calls) == 1
    assert store.hold_calls[0][1] is None
    assert store.idempotency_key == "document-ingestion:" + str(store.version_id) + ":initial"
    assert store.next_action_at == original_next_action_at
    assert [request.idempotency_key for request in ai.submit_requests] == [store.idempotency_key]

    later = datetime.now(UTC) + timedelta(seconds=config.worker_backoff_max_seconds + 1)
    assert store.claim_next(later, config.worker_lease_seconds) is None

    restarted_worker = IngestionWorker(store, ai, config)
    assert asyncio.run(restarted_worker.run_once()) is False
    assert store.claim_calls == 1
    assert [request.idempotency_key for request in ai.submit_requests] == [store.idempotency_key]


def test_reconciliation_hold_preserves_known_remote_identity():
    store = _Store()
    store.ai_job_id = "remote-execution-17"
    item = ClaimedIngestion(
        job_id=store.job_id,
        version_id=store.version_id,
        document_id=store.document_id,
        idempotency_key=store.idempotency_key,
        ai_job_id=store.ai_job_id,
        lease_token=uuid4(),
        attempt_number=2,
    )

    store.hold_for_reconciliation(item, ai_job_id=item.ai_job_id, now=datetime.now(UTC))

    assert store.ai_job_id == "remote-execution-17"
    assert store.hold_calls[0][0] == store.idempotency_key


def test_normal_dependency_failure_remains_claimable_after_its_retry_time():
    store = _ScheduledStore()
    now = datetime.now(UTC)
    item = store.claim_next(now, lease_seconds=60)
    assert item is not None
    retry_at = now + timedelta(seconds=5)
    store.defer(
        item,
        next_action_at=retry_at,
        error_code="AI_DEPENDENCY_UNAVAILABLE",
    )

    assert store.claim_next(retry_at - timedelta(seconds=1), lease_seconds=60) is None
    retry = store.claim_next(retry_at + timedelta(seconds=1), lease_seconds=60)

    assert retry is not None
    assert retry.idempotency_key == item.idempotency_key
    assert store.error_code != "AI_IDEMPOTENCY_CONFLICT_REVIEW"


def test_mismatched_ai_identity_is_never_activated():
    store = _Store()
    ai = MockAIClient()
    ai.submit_behaviors.append(
        AIJobResult(
            remote_job_id="remote-1",
            local_job_id=store.job_id,
            document_id=uuid4(),
            version_id=store.version_id,
            status=AIJobStatus.PROCESSING,
        )
    )
    worker = IngestionWorker(store, ai, _settings(), random_uniform=lambda low, _high: low)

    asyncio.run(worker.run_once())
    assert store.finished == []
    assert store.failed == []
    assert store.defer_calls[0][1] == "AI_RESPONSE_UNVERIFIED"


def test_untrusted_index_reference_is_never_activated():
    store = _Store()
    ai = MockAIClient()
    ai.submit_behaviors.append(
        AIJobResult(
            remote_job_id="remote-1",
            local_job_id=store.job_id,
            document_id=store.document_id,
            version_id=store.version_id,
            status=AIJobStatus.SUCCEEDED,
            index_ref="index\r\nX-Injected: true",
            index_ready=True,
        )
    )
    worker = IngestionWorker(store, ai, _settings(), random_uniform=lambda low, _high: low)

    asyncio.run(worker.run_once())

    assert store.finished == []
    assert store.failed == []
    assert store.defer_calls[0][1] == "AI_RESPONSE_UNVERIFIED"


def test_circuit_breaker_stops_claiming_after_repeated_dependency_failures():
    store = _Store()
    ai = MockAIClient()
    ai.submit_behaviors.extend([AIUnavailable("down"), AIUnavailable("down")])
    clock = [100.0]
    worker = IngestionWorker(
        store,
        ai,
        _settings(worker_circuit_failure_threshold=2, worker_circuit_cooldown_seconds=30),
        monotonic=lambda: clock[0],
        random_uniform=lambda low, _high: low,
    )

    asyncio.run(worker.run_once())
    asyncio.run(worker.run_once())
    calls_after_open = store.claim_calls
    assert asyncio.run(worker.run_once()) is False
    assert store.claim_calls == calls_after_open
    clock[0] += 31
    assert asyncio.run(worker.run_once()) is True


def test_poll_uses_retry_after_and_starter_limits():
    store = _Store()
    store.ai_job_id = "remote-1"
    ai = MockAIClient()
    ai.poll_behaviors.append(
        AIJobResult(
            remote_job_id="remote-1",
            local_job_id=store.job_id,
            document_id=store.document_id,
            version_id=store.version_id,
            status=AIJobStatus.PROCESSING,
            retry_after_seconds=12,
        )
    )
    before = datetime.now(UTC)
    worker = IngestionWorker(store, ai, _settings())

    asyncio.run(worker.run_once())
    next_action = store.defer_calls[0][0]
    assert 11 <= (next_action - before).total_seconds() <= 13


def test_exponential_delay_is_bounded_for_extremely_large_attempt_numbers():
    worker = IngestionWorker(
        _Store(),
        MockAIClient(),
        _settings(),
        random_uniform=lambda low, _high: low,
    )
    assert worker._retry_delay(10**9, None) <= 300
    assert worker._poll_delay(10**9, None) <= 30


def test_worker_recovers_published_upload_without_deleting_orphan_on_failure(tmp_path):
    store = _Store()
    storage = LocalFileStorage(tmp_path)
    filename = "lesson.pdf"
    content = b"%PDF-1.7\nminimal controlled fixture\n%%EOF"
    storage.write("v1/doc/version", BytesIO(content))
    upload = RecoverableUpload(
        document_id=store.document_id,
        version_id=store.version_id,
        storage_key="v1/doc/version",
        original_filename=filename,
        mime_type="application/pdf",
    )
    store.uploads = [upload]

    class Scanner:
        async def scan(self, stream, *, filename, mime_type):
            assert filename == "lesson.pdf"
            assert mime_type == "application/pdf"
            assert stream.read().startswith(b"%PDF-")

    worker = IngestionWorker(
        store,
        MockAIClient(),
        _settings(worker_upload_recovery_grace_seconds=1),
        storage=storage,
        upload_scanner=Scanner(),
    )

    assert asyncio.run(worker.run_once()) is True
    assert len(store.recovered) == 1
    assert store.recovered[0][1].size_bytes == len(content)
    assert storage.exists(upload.storage_key)


def test_worker_does_not_delete_a_published_object_when_scanner_rejects_it(tmp_path):
    store = _Store()
    storage = LocalFileStorage(tmp_path)
    content = b"%PDF-1.7\nminimal controlled fixture\n%%EOF"
    storage.write("v1/doc/version", BytesIO(content))
    upload = RecoverableUpload(
        document_id=store.document_id,
        version_id=store.version_id,
        storage_key="v1/doc/version",
        original_filename="lesson.pdf",
        mime_type="application/pdf",
    )
    store.uploads = [upload]

    class RejectingScanner:
        async def scan(self, _stream, *, filename, mime_type):
            raise MalwareDetected("fixture rejected")

    worker = IngestionWorker(
        store,
        MockAIClient(),
        _settings(worker_upload_recovery_grace_seconds=1),
        storage=storage,
        upload_scanner=RejectingScanner(),
    )

    assert asyncio.run(worker.run_once()) is True
    assert store.upload_failures == [upload]
    assert store.recovered == []
    assert storage.exists(upload.storage_key)
