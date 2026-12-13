from __future__ import annotations

import os
import time
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, update

from services.document.metadata import DeletionJob, DocumentVersion
from services.document.metadata import Document as DocumentRow
from services.rag.indexing.metadata import DocumentIndexingRun, RetrievalGeneration
from services.rag.indexing.qdrant_store import collection_name
from services.rag.routes import create_app
from services.rag.worker.bootstrap import Runtime
from services.rag.worker.job_models import IngestionJob, OperationAudit


def wait_for(client, job_id, status, timeout=60):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        response = client.get(
            f"/v1/jobs/{job_id}",
            headers={"X-Internal-Token": "local-rag-token"},
        )
        assert response.status_code == 200
        last = response.json()
        if last["status"] == status:
            return last
        if last["status"] in {"FAILED", "NEEDS_REVIEW", "CANCELLED"}:
            raise AssertionError(last)
        time.sleep(0.2)
    raise TimeoutError(f"expected {status}; last={last}")


@pytest.mark.integration
def test_worker_api_upload_retry_delete_restore_and_metrics(tmp_path):
    document_url = os.environ.get("DOCUMENT_TEST_DATABASE_URL")
    rag_url = os.environ.get("RAG_TEST_DATABASE_URL")
    if not document_url or not rag_url:
        pytest.skip("isolated PostgreSQL test database URLs are not configured")
    os.environ["DOCUMENT_DATABASE_URL"] = document_url
    os.environ["RAG_DATABASE_URL"] = rag_url
    required = ("DOCUMENT_DATABASE_URL", "RAG_DATABASE_URL", "RAG_S3_BUCKET")
    if any(not os.environ.get(name) for name in required):
        pytest.skip("real worker API settings are not configured")
    from services.rag.ingestion.cli import DeterministicTestEncoder

    runtime = Runtime(encoder=DeterministicTestEncoder(), work_root=tmp_path / "worker")
    tenant_id = uuid.uuid4()
    source_key = f"uploads/{tenant_id}/{uuid.uuid4()}/lesson.md"
    runtime.cleanup_storage.put_bytes(
        source_key,
        ("# Bài học về nước\n\nNước sôi ở 100 °C ở điều kiện thường. " * 8).encode(),
    )
    document_id = None
    generation_id = None
    try:
        with TestClient(create_app(runtime=runtime)) as client:
            assert client.get("/health/ready").status_code == 200
            unauthorized = client.post(
                "/v1/jobs/uploads",
                json={"source_key": source_key, "tenant_id": str(uuid.uuid4())},
            )
            assert unauthorized.status_code == 401
            cross_tenant = client.post(
                "/v1/jobs/uploads",
                headers={"X-Internal-Token": "local-rag-token"},
                json={"source_key": source_key, "tenant_id": str(uuid.uuid4())},
            )
            assert cross_tenant.status_code == 403

            assert runtime.manager.stop() is True
            runtime.jobs.global_queued = 1
            runtime.jobs.per_tenant_queued = 1
            blocked = runtime.jobs.enqueue(
                job_type="UPLOAD",
                document_id=uuid.uuid4(),
                version_id=None,
                tenant_id=uuid.uuid4(),
                payload={"source_key": "queue-capacity-fixture"},
            )
            overloaded = client.post(
                "/v1/jobs/uploads",
                headers={"X-Internal-Token": "local-rag-token"},
                json={"source_key": source_key, "tenant_id": str(tenant_id)},
            )
            assert overloaded.status_code == 429
            assert overloaded.headers["Retry-After"] == "5"
            with runtime.document_engine.begin() as connection:
                connection.execute(
                    delete(IngestionJob).where(IngestionJob.id == blocked["id"])
                )
            runtime.jobs.global_queued = 100
            runtime.jobs.per_tenant_queued = 20
            runtime.manager.start()

            response = client.post(
                "/v1/jobs/uploads",
                headers={"X-Internal-Token": "local-rag-token"},
                json={"source_key": source_key, "tenant_id": str(tenant_id)},
            )
            assert response.status_code == 202
            job = response.json()
            document_id = job["document_id"]
            generation_id = job["payload"]["generation_id"]
            published = wait_for(client, job["id"], "SUCCEEDED")
            assert published["version_id"] is not None
            lineage = client.get(
                f"/v1/documents/{document_id}/lineage",
                headers={"X-Internal-Token": "local-rag-token"},
            )
            assert lineage.status_code == 200

            with runtime.document_engine.begin() as connection:
                connection.execute(
                    update(IngestionJob)
                    .where(IngestionJob.id == job["id"])
                    .values(status="FAILED", error_code="TEST_RETRY")
                )
            retried = client.post(
                f"/v1/jobs/{job['id']}/retry",
                headers={"X-Internal-Token": "local-rag-token"},
                json={"indexing": False},
            )
            assert retried.status_code == 202
            wait_for(client, job["id"], "SUCCEEDED")

            with runtime.document_engine.begin() as connection:
                connection.execute(
                    update(IngestionJob)
                    .where(IngestionJob.id == job["id"])
                    .values(status="NEEDS_REVIEW", error_code="QUALITY_GATE")
                )
            invalid_review = client.post(
                f"/v1/jobs/{job['id']}/review",
                headers={"X-Internal-Token": "local-rag-token"},
                json={
                    "decision": "RETRY_INDEXING",
                    "reviewed_by": str(uuid.uuid4()),
                    "reason_code": "WRONG_STAGE",
                },
            )
            assert invalid_review.status_code == 400
            reviewer_id = uuid.uuid4()
            reviewed = client.post(
                f"/v1/jobs/{job['id']}/review",
                headers={"X-Internal-Token": "local-rag-token"},
                json={
                    "decision": "RETRY_IDP",
                    "reviewed_by": str(reviewer_id),
                    "reason_code": "SOURCE_CORRECTED",
                },
            )
            assert reviewed.status_code == 202
            wait_for(client, job["id"], "SUCCEEDED")

            deleted = client.post(
                f"/v1/documents/{document_id}/delete",
                headers={"X-Internal-Token": "local-rag-token"},
                json={
                    "requested_by": str(uuid.uuid4()),
                    "reason_code": "TEST_DELETE",
                    "mode": "SOFT_DELETE",
                },
            )
            assert deleted.status_code == 202
            deletion_job = deleted.json()
            wait_for(client, deletion_job["id"], "SUCCEEDED")
            restored = client.post(
                f"/v1/documents/{document_id}/restore",
                headers={"X-Internal-Token": "local-rag-token"},
            )
            assert restored.status_code == 200
            metrics = client.get(
                "/metrics", headers={"X-Internal-Token": "local-rag-token"}
            )
            assert metrics.status_code == 200
            assert metrics.json()["events"]["succeeded"] >= 2
            alerts = client.get(
                "/alerts", headers={"X-Internal-Token": "local-rag-token"}
            )
            assert alerts.status_code == 200
            assert isinstance(alerts.json()["alerts"], list)
            prometheus = client.get(
                "/metrics.prom", headers={"X-Internal-Token": "local-rag-token"}
            )
            assert "rag_jobs_by_status" in prometheus.text
            assert "rag_index_coverage" in prometheus.text
            audited = client.get(
                "/v1/audit",
                headers={"X-Internal-Token": "local-rag-token"},
                params={"document_id": document_id},
            )
            assert audited.status_code == 200
            actions = {item["action"] for item in audited.json()}
            assert {
                "UPLOAD",
                "RETRY",
                "REVIEW",
                "PUBLISH",
                "DELETE",
                "RESTORE",
            } <= actions
            assert any(
                item["action"] == "REVIEW"
                and item["actor_id"] == str(reviewer_id)
                and item["reason_code"] == "SOURCE_CORRECTED"
                for item in audited.json()
            )
            assert "source_key" not in audited.text
            assert "Nước sôi" not in audited.text
    finally:
        if document_id:
            with runtime.document_engine.begin() as connection:
                connection.execute(
                    delete(OperationAudit).where(
                        OperationAudit.document_id == document_id
                    )
                )
                connection.execute(
                    delete(DeletionJob).where(DeletionJob.document_id == document_id)
                )
                connection.execute(
                    delete(DocumentVersion).where(
                        DocumentVersion.document_id == document_id
                    )
                )
                connection.execute(
                    delete(DocumentRow).where(DocumentRow.id == document_id)
                )
        if generation_id:
            with runtime.ai_engine.begin() as connection:
                connection.execute(
                    delete(DocumentIndexingRun).where(
                        DocumentIndexingRun.generation_id == generation_id
                    )
                )
                connection.execute(
                    delete(RetrievalGeneration).where(
                        RetrievalGeneration.id == generation_id
                    )
                )
        if document_id:
            with runtime.document_engine.begin() as connection:
                connection.execute(
                    delete(IngestionJob).where(IngestionJob.document_id == document_id)
                )
        prefixes = [source_key.rsplit("/", 1)[0] + "/"]
        if document_id:
            prefixes.append(f"documents/{document_id}/")
        if generation_id:
            prefixes.append(f"ai/corpora/{generation_id}/")
        for prefix in prefixes:
            for item in runtime.cleanup_storage.list(prefix):
                runtime.cleanup_storage.delete(item["Key"])
        if runtime.qdrant and generation_id:
            from qdrant_client import QdrantClient

            client = QdrantClient(url=os.environ["QDRANT_URL"])
            name = collection_name(generation_id)
            if client.collection_exists(name):
                client.delete_collection(name)
            client.close()
        runtime.stop()
