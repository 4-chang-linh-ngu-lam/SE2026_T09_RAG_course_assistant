from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, delete

from services.rag.worker.job_models import IngestionJob, OperationAudit
from services.rag.worker.job_repository import JobRepository, QueueBackpressureError


def test_worker_tables_use_the_isolated_document_data_schema():
    assert IngestionJob.__table__.schema == "document_data"
    assert OperationAudit.__table__.schema == "document_data"


@pytest.mark.integration
def test_repository_priority_tenant_fairness_and_expired_requeue():
    url = os.environ.get("DOCUMENT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("DOCUMENT_TEST_DATABASE_URL is not configured")
    engine = create_engine(url)
    repository = JobRepository(engine, per_tenant_running=1, global_running=3)
    tenant_a, tenant_b, tenant_c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    try:
        low = repository.enqueue(
            job_type="UPLOAD",
            document_id=uuid.uuid4(),
            version_id=None,
            tenant_id=tenant_a,
            priority=200,
            payload={"source_key": "low"},
        )
        high = repository.enqueue(
            job_type="UPLOAD",
            document_id=uuid.uuid4(),
            version_id=None,
            tenant_id=tenant_a,
            priority=50,
            payload={"source_key": "high"},
        )
        other = repository.enqueue(
            job_type="UPLOAD",
            document_id=uuid.uuid4(),
            version_id=None,
            tenant_id=tenant_b,
            priority=100,
            payload={"source_key": "other"},
        )
        repository.enqueue(
            job_type="UPLOAD",
            document_id=uuid.uuid4(),
            version_id=None,
            tenant_id=tenant_b,
            priority=150,
            payload={"source_key": "other-overflow"},
        )
        independent = repository.enqueue(
            job_type="UPLOAD",
            document_id=uuid.uuid4(),
            version_id=None,
            tenant_id=tenant_c,
            priority=125,
            payload={"source_key": "independent"},
        )
        first = repository.claim(worker_id="worker-a", lease_seconds=10)
        second = repository.claim(worker_id="worker-b", lease_seconds=10)
        third = repository.claim(worker_id="worker-c", lease_seconds=10)
        fourth = repository.claim(worker_id="worker-d", lease_seconds=10)
        assert first["id"] == high["id"]
        assert second["id"] == other["id"]
        assert third["id"] == independent["id"]
        assert fourth is None
        repository.complete(
            first["id"], first["attempt_token"], result={"status": "done"}
        )
        third = repository.claim(worker_id="worker-c", lease_seconds=10)
        assert third["id"] == low["id"]

        with engine.begin() as connection:
            connection.execute(
                IngestionJob.__table__.update()
                .where(IngestionJob.id == third["id"])
                .values(lease_expires_at="2000-01-01T00:00:00Z")
            )
        assert repository.requeue_expired() == [third["id"]]
    finally:
        with engine.begin() as connection:
            connection.execute(delete(OperationAudit))
            connection.execute(delete(IngestionJob))
        engine.dispose()


@pytest.mark.integration
def test_repository_backpressure_rejects_queue_overflow():
    url = os.environ.get("DOCUMENT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("DOCUMENT_TEST_DATABASE_URL is not configured")
    engine = create_engine(url)
    repository = JobRepository(
        engine,
        per_tenant_queued=1,
        global_queued=1,
        audit_enabled=False,
    )
    tenant_id = uuid.uuid4()
    document_ids = [uuid.uuid4(), uuid.uuid4()]
    try:
        repository.enqueue(
            job_type="UPLOAD",
            document_id=document_ids[0],
            version_id=None,
            tenant_id=tenant_id,
            payload={"source_key": "first"},
        )
        with pytest.raises(QueueBackpressureError):
            repository.enqueue(
                job_type="UPLOAD",
                document_id=document_ids[1],
                version_id=None,
                tenant_id=tenant_id,
                payload={"source_key": "overflow"},
            )
    finally:
        with engine.begin() as connection:
            connection.execute(
                delete(IngestionJob).where(IngestionJob.document_id.in_(document_ids))
            )
        engine.dispose()


@pytest.mark.integration
def test_manual_fence_invalidates_only_expected_attempt():
    url = os.environ.get("DOCUMENT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("DOCUMENT_TEST_DATABASE_URL is not configured")
    engine = create_engine(url)
    repository = JobRepository(engine)
    document_id = uuid.uuid4()
    try:
        job = repository.enqueue(
            job_type="UPLOAD",
            document_id=document_id,
            version_id=None,
            tenant_id=uuid.uuid4(),
            payload={"source_key": "fence"},
        )
        claimed = repository.claim(worker_id="fence-worker", lease_seconds=30)
        with pytest.raises(ValueError, match="expected running attempt"):
            repository.fence(job["id"], uuid.uuid4(), reason_code="WRONG_TOKEN")
        fenced = repository.fence(
            job["id"], claimed["attempt_token"], reason_code="MANUAL_FENCE_TEST"
        )
        assert fenced["status"] == "QUEUED"
        assert fenced["attempt_token"] is None
        with pytest.raises(RuntimeError, match="lost job lease"):
            repository.heartbeat(job["id"], claimed["attempt_token"], lease_seconds=30)
    finally:
        with engine.begin() as connection:
            connection.execute(
                delete(OperationAudit).where(OperationAudit.document_id == document_id)
            )
            connection.execute(
                delete(IngestionJob).where(IngestionJob.document_id == document_id)
            )
        engine.dispose()
