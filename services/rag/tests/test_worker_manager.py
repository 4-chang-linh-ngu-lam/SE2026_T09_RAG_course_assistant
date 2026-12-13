from __future__ import annotations

import threading
import time
import uuid

from services.rag.worker.scheduler import WorkerManager, classify_error
from services.rag.worker.worker_metrics import WorkerMetrics


class Repository:
    def __init__(self):
        self.jobs = []
        self.requeued = []

    def claim(self, **kwargs):
        return self.jobs.pop(0) if self.jobs else None

    def heartbeat(self, *args, **kwargs):
        return None

    def complete(self, *args, **kwargs):
        return None

    def needs_review(self, *args, **kwargs):
        return None

    def retryable(self, *args, **kwargs):
        return None

    def terminal(self, *args, **kwargs):
        raise AssertionError("retryable error must not be terminal")

    def requeue_expired(self):
        self.requeued.append("expired")
        return []

    def counts(self):
        return {"by_status": {}, "oldest_queued_seconds": 0}


class Reconciler:
    def scan(self):
        return {"orphans": [], "missing_artifacts": []}


def test_manager_graceful_shutdown_and_metrics():
    repository = Repository()
    manager = WorkerManager(
        repository,
        runner=type("Runner", (), {"run": lambda self, job: {"status": "PUBLISHED"}})(),
        poll_seconds=0.01,
        reconciler=Reconciler(),
        shutdown_timeout=2,
        reaper_seconds=0.01,
        reconciler_seconds=0.01,
    )
    repository.jobs.append(
        {
            "id": uuid.uuid4(),
            "document_id": uuid.uuid4(),
            "version_id": uuid.uuid4(),
            "tenant_id": uuid.uuid4(),
            "attempts": 1,
            "attempt_token": uuid.uuid4(),
        }
    )
    manager.start()
    assert manager.stop() is True
    assert manager.metrics.snapshot(repository)["events"]["succeeded"] == 1
    assert repository.requeued


def test_error_taxonomy_does_not_retry_invalid_input():
    assert classify_error(ValueError("bad")) == "INVALID_INPUT"
    assert classify_error(TimeoutError()) == "TIMEOUT"
    assert classify_error(PermissionError()) == "AUTHORIZATION_FAILED"


def test_retryable_error_goes_to_backoff():
    repository = Repository()
    manager = WorkerManager(
        repository,
        runner=type(
            "Runner",
            (),
            {"run": lambda self, job: (_ for _ in ()).throw(TimeoutError())},
        )(),
        poll_seconds=0.01,
        shutdown_timeout=2,
    )
    repository.jobs.append(
        {
            "id": uuid.uuid4(),
            "document_id": uuid.uuid4(),
            "version_id": uuid.uuid4(),
            "tenant_id": uuid.uuid4(),
            "attempts": 1,
            "attempt_token": uuid.uuid4(),
        }
    )
    manager.start()
    assert manager.stop() is True
    assert manager.metrics.snapshot(repository)["events"]["retry_scheduled"] == 1


def test_lost_lease_does_not_kill_worker_thread():
    class StaleRepository(Repository):
        def __init__(self):
            super().__init__()
            self.failed = threading.Event()

        def heartbeat(self, *args, **kwargs):
            raise RuntimeError("worker lost job lease")

        def retryable(self, *args, **kwargs):
            self.failed.set()
            raise RuntimeError("stale worker cannot retry job")

    class SlowRunner:
        def run(self, job):
            time.sleep(1.1)
            return {"status": "PUBLISHED"}

    repository = StaleRepository()
    manager = WorkerManager(
        repository,
        runner=SlowRunner(),
        poll_seconds=0.01,
        lease_seconds=3,
        shutdown_timeout=2,
    )
    repository.jobs.append(
        {
            "id": uuid.uuid4(),
            "document_id": uuid.uuid4(),
            "version_id": uuid.uuid4(),
            "tenant_id": uuid.uuid4(),
            "attempts": 1,
            "attempt_token": uuid.uuid4(),
        }
    )
    manager.start()
    assert repository.failed.wait(2)
    assert manager.stop() is True
    assert manager.metrics.snapshot(repository)["events"]["job_state_write_failed"] == 1


def test_metrics_percentiles():
    metrics = WorkerMetrics()
    metrics.record("a", seconds=1)
    metrics.record("a", seconds=3)
    snapshot = metrics.snapshot()
    assert snapshot["durations"]["job"]["p50"] == 2
    assert snapshot["durations"]["job"]["p95"] == 2.9


def test_manager_supports_multiple_job_threads():
    class ConcurrentRepository(Repository):
        def __init__(self):
            super().__init__()
            self.completed = 0
            self.done = threading.Event()

        def complete(self, *args, **kwargs):
            self.completed += 1
            if self.completed == 2:
                self.done.set()

    repository = ConcurrentRepository()
    manager = WorkerManager(
        repository,
        runner=type("Runner", (), {"run": lambda self, job: {"status": "PUBLISHED"}})(),
        poll_seconds=0.01,
        job_threads=2,
        shutdown_timeout=2,
    )
    for _ in range(2):
        repository.jobs.append(
            {
                "id": uuid.uuid4(),
                "document_id": uuid.uuid4(),
                "version_id": uuid.uuid4(),
                "tenant_id": uuid.uuid4(),
                "attempts": 1,
                "attempt_token": uuid.uuid4(),
            }
        )
    manager.start()
    assert repository.done.wait(1)
    assert manager.stop() is True
    assert repository.completed == 2


def test_metrics_alerts_cover_queue_retry_missing_and_coverage():
    metrics = WorkerMetrics(queue_age_threshold=1, retry_ratio_threshold=0.2)
    metrics.record("retry_scheduled")
    metrics.record("lease_reclaimed")
    metrics.set_gauge("missing_artifacts", 1)
    repository = type(
        "Repository",
        (),
        {
            "counts": lambda self: {
                "by_status": {"FAILED": 1},
                "oldest_queued_seconds": 5,
            }
        },
    )()

    snapshot = metrics.snapshot(repository)

    assert {alert["code"] for alert in snapshot["alerts"]} == {
        "QUEUE_AGE",
        "LEASE_EXPIRY",
        "RETRY_STORM",
        "MISSING_ARTIFACTS",
        "INCOMPLETE_COVERAGE",
    }
    assert snapshot["gauges"]["index_coverage"] == 0
    assert snapshot["gauges"]["missing_artifacts"] == 1
