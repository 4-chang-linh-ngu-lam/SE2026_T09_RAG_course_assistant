import hashlib
from datetime import UTC, datetime, timedelta
from typing import ClassVar
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.background_worker import _new_correlation_id
from app.common.errors import AppError
from app.config import Settings
from app.main import create_app
from app.modules.indexing.builder import _complete_ingestion_fence
from app.modules.indexing.ingestion import (
    _canonical_publish_allowed,
    _canonical_quality_detail_event,
    _canonical_rejection_event,
    process_next_ingestion_job,
    recover_stale_ingestion_jobs,
)
from app.modules.indexing.ingestion_models import IngestionJob, IngestionJobStatus
from app.modules.indexing.models import IndexedDocumentVersion, IndexStatus
from app.runtime.rag_runtime import RagRuntime


def test_canonical_rejection_event_uses_only_fixed_gate_categories():
    assert _canonical_rejection_event(None) == "ingestion_canonical_report_rejected"
    assert _canonical_rejection_event({"ingestion_pass": False}) == "ingestion_canonical_structure_rejected"
    assert _canonical_rejection_event({"ingestion_pass": True, "ingestion_quality_pass": False}) == (
        "ingestion_canonical_quality_rejected"
    )
    assert _canonical_rejection_event(
        {"ingestion_pass": True, "ingestion_quality_pass": True, "ingestion_review_assisted_pass": False}
    ) == "ingestion_canonical_review_rejected"
    assert _canonical_rejection_event(
        {
            "ingestion_pass": True,
            "ingestion_quality_pass": True,
            "ingestion_review_assisted_pass": True,
            "output_validation_errors": ["private-source-path"],
        }
    ) == "ingestion_canonical_output_validation_rejected"
    assert _canonical_rejection_event(
        {
            "ingestion_pass": True,
            "ingestion_quality_pass": True,
            "ingestion_review_assisted_pass": True,
            "output_validation_errors": [],
        }
    ) == "ingestion_canonical_publish_policy_rejected"


def test_partial_publish_only_relaxes_policy_after_all_quality_gates_pass():
    report = {
        "ingestion_auto_publish_pass": False,
        "ingestion_pass": True,
        "ingestion_quality_pass": True,
        "ingestion_review_assisted_pass": True,
        "output_validation_errors": [],
    }
    assert not _canonical_publish_allowed(report, allow_review_assisted_partial_publish=False)
    assert _canonical_publish_allowed(report, allow_review_assisted_partial_publish=True)

    for field in (
        "ingestion_pass",
        "ingestion_quality_pass",
        "ingestion_review_assisted_pass",
    ):
        rejected = {**report, field: False}
        assert not _canonical_publish_allowed(
            rejected, allow_review_assisted_partial_publish=True
        )

    rejected_output = {**report, "output_validation_errors": ["invalid_output"]}
    assert not _canonical_publish_allowed(
        rejected_output, allow_review_assisted_partial_publish=True
    )


def test_review_assisted_partial_publish_setting_defaults_closed(monkeypatch):
    name = "AI_INGESTION_ALLOW_REVIEW_ASSISTED_PARTIAL_PUBLISH"
    monkeypatch.delenv(name, raising=False)
    assert Settings().ai_ingestion_allow_review_assisted_partial_publish is False
    monkeypatch.setenv(name, "true")
    assert Settings().ai_ingestion_allow_review_assisted_partial_publish is True


def test_worker_correlation_id_uses_the_canonical_uuid_wire_format():
    correlation_id = _new_correlation_id()
    assert correlation_id == str(UUID(correlation_id))


@pytest.mark.parametrize(
    ("quality", "expected"),
    [
        ({"formula_count": 2, "formulas_valid": 1}, "ingestion_canonical_quality_formula_rejected"),
        ({"layout_review_pages": [1]}, "ingestion_canonical_quality_layout_rejected"),
        ({"review_codes": {"LOW_CONFIDENCE": 1}}, "ingestion_canonical_quality_text_confidence_rejected"),
        ({"review_codes": {"TEXT_OCR_RECOVERY_LOW_QUALITY": 1}}, "ingestion_canonical_quality_text_recovery_rejected"),
        ({"review_codes": {"VLM_UNSCORED_REVIEW": 1}}, "ingestion_canonical_quality_text_unscored_rejected"),
        ({"text_review_blocks": 1}, "ingestion_canonical_quality_text_rejected"),
        ({"page_quality": [{"status": "failed"}]}, "ingestion_canonical_quality_page_rejected"),
        ({"text_review_blocks": 0}, "ingestion_canonical_quality_rejected"),
    ],
)
def test_canonical_quality_detail_uses_only_fixed_safe_events(quality, expected):
    assert _canonical_quality_detail_event({"quality": quality}) == expected


def test_canonical_publish_allowed_respects_relax_quality_gate_flag():
    from app.modules.indexing.ingestion import _canonical_publish_allowed

    report = {
        "ingestion_pass": True,
        "ingestion_quality_pass": False,
        "ingestion_review_assisted_pass": False,
        "ingestion_auto_publish_pass": False,
        "output_validation_errors": [],
    }
    assert _canonical_publish_allowed(report, allow_review_assisted_partial_publish=True) is False
    assert (
        _canonical_publish_allowed(
            report,
            allow_review_assisted_partial_publish=True,
            relax_quality_gate=True,
        )
        is True
    )
    assert (
        _canonical_publish_allowed(
            {**report, "output_validation_errors": ["broken_schema"]},
            allow_review_assisted_partial_publish=True,
            relax_quality_gate=True,
        )
        is False
    )


def test_document_submit_is_durable_idempotent_and_poll_is_identity_scoped(
    service_auth, sqlite_db
):
    settings = service_auth.settings(
        ai_database_url=None,
        document_api_url="http://document.test",
    )
    app = create_app(settings)
    local_job_id, document_id, version_id = uuid4(), uuid4(), uuid4()
    request = {
        "local_job_id": str(local_job_id),
        "document_id": str(document_id),
        "version_id": str(version_id),
        "file_url": f"http://document.test/internal/v1/versions/{version_id}/file",
        "file_headers": {"X-Ingestion-Job-ID": str(local_job_id)},
    }
    headers = {
        "Authorization": f"Bearer {service_auth.token('document', {'ai:ingestion:submit'})}",
        "Idempotency-Key": str(local_job_id),
    }
    with TestClient(app) as client:
        app.state.database = sqlite_db
        submitted = client.post("/internal/v1/ingestion-jobs", json=request, headers=headers)
        assert submitted.status_code == 202
        receipt = submitted.json()
        assert receipt == {
            "job_id": receipt["job_id"],
            "local_job_id": str(local_job_id),
            "document_id": str(document_id),
            "version_id": str(version_id),
            "status": "ACCEPTED",
            "index_ref": None,
            "index_ready": False,
            "error_code": None,
        }
        assert str(UUID(receipt["job_id"])) == receipt["job_id"]
        duplicate = client.post("/internal/v1/ingestion-jobs", json=request, headers=headers)
        assert duplicate.status_code == 202
        assert duplicate.json()["job_id"] == receipt["job_id"]

        conflict = client.post(
            "/internal/v1/ingestion-jobs",
            json={**request, "document_id": str(uuid4())},
            headers=headers,
        )
        assert conflict.status_code == 409
        with sqlite_db.SessionLocal() as session:
            assert session.scalar(select(func.count()).select_from(IngestionJob)) == 1

        status_headers = {
            "Authorization": f"Bearer {service_auth.token('document', {'ai:ingestion:status'})}"
        }
        status = client.get(
            f"/internal/v1/ingestion-jobs/{receipt['job_id']}?local_job_id={local_job_id}",
            headers=status_headers,
        )
        assert status.status_code == 200
        assert status.json() == receipt
        assert (
            client.get(
                f"/internal/v1/ingestion-jobs/{receipt['job_id']}?local_job_id={uuid4()}",
                headers=status_headers,
            ).status_code
            == 404
        )


def test_document_submit_rejects_changed_url_headers_key_and_scope(service_auth, sqlite_db):
    settings = service_auth.settings(ai_database_url=None, document_api_url="http://document.test")
    app = create_app(settings)
    local_job_id, document_id, version_id = uuid4(), uuid4(), uuid4()
    request = {
        "local_job_id": str(local_job_id),
        "document_id": str(document_id),
        "version_id": str(version_id),
        "file_url": f"http://document.test/internal/v1/versions/{version_id}/file",
        "file_headers": {"X-Ingestion-Job-ID": str(local_job_id)},
    }
    headers = {
        "Authorization": f"Bearer {service_auth.token('document', {'ai:ingestion:submit'})}",
        "Idempotency-Key": str(local_job_id),
    }
    with TestClient(app) as client:
        app.state.database = sqlite_db
        assert (
            client.post(
                "/internal/v1/ingestion-jobs",
                json={**request, "file_url": request["file_url"].replace("document.test", "evil.test")},
                headers=headers,
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/internal/v1/ingestion-jobs",
                json={**request, "file_headers": {"X-Ingestion-Job-ID": str(uuid4())}},
                headers=headers,
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/internal/v1/ingestion-jobs",
                json=request,
                headers={
                    "Authorization": f"Bearer {service_auth.token('document', {'ai:ingestion:status'})}",
                    "Idempotency-Key": str(local_job_id),
                },
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/internal/v1/ingestion-jobs",
                json=request,
                headers={**headers, "Idempotency-Key": str(uuid4())},
            ).status_code
            == 422
        )
        assert client.post("/internal/v1/ingestion-jobs", json=request).status_code == 401


def test_ingestion_worker_verifies_job_scoped_file_checksum_and_publishes_index(
    service_auth, sqlite_db, tmp_path, monkeypatch
):
    settings = service_auth.settings(
        ai_database_url=None,
        document_api_url="http://document.test",
        ai_index_root=tmp_path / "index-root",
        ai_embedding_model_path=tmp_path / "encoder.onnx",
        ai_embedding_tokenizer_path=tmp_path / "tokenizer.json",
        ai_embedding_repo="test/encoder",
        ai_embedding_revision="test-revision",
        ai_embedding_variant="test-fp32",
    )
    settings.ai_index_root.mkdir()

    class Encoder:
        identity: ClassVar = {"adapter": "test", "dimension": 8, "passage_prefix": ""}

        class Counter:
            identity: ClassVar = {"kind": "test_words", "unit": "tokens", "version": 1}

            def count(self, text: str) -> int:
                return max(1, len(text.split()))

        counter = Counter()

        def encode(self, texts, **_kwargs):
            import numpy as np

            vectors = np.ones((len(texts), 8), dtype=np.float32)
            vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
            return vectors, {"items": len(texts)}

    monkeypatch.setattr(RagRuntime, "encoder", lambda _self: Encoder())
    app = create_app(settings)
    local_job_id, document_id, version_id = uuid4(), uuid4(), uuid4()
    source = "Chương 1. Thực vật.\nCây xanh hấp thụ ánh sáng để thực hiện quá trình quang hợp.\n"
    source_bytes = source.encode("utf-8")
    source_hash = hashlib.sha256(source_bytes).hexdigest()
    correlation_id = str(uuid4())

    def file_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/internal/v1/versions/{version_id}/file"
        assert request.headers["X-Ingestion-Job-ID"] == str(local_job_id)
        assert request.headers["X-Correlation-ID"] == correlation_id
        assert request.headers["Authorization"].startswith("Bearer ")
        return httpx.Response(
            200,
            content=source_bytes,
            headers={
                "Content-Type": "text/plain",
                "Content-Length": str(len(source_bytes)),
                "X-Content-SHA256": source_hash,
                "X-Correlation-ID": correlation_id,
            },
        )

    request = {
        "local_job_id": str(local_job_id),
        "document_id": str(document_id),
        "version_id": str(version_id),
        "file_url": f"http://document.test/internal/v1/versions/{version_id}/file",
        "file_headers": {"X-Ingestion-Job-ID": str(local_job_id)},
    }
    submit_headers = {
        "Authorization": f"Bearer {service_auth.token('document', {'ai:ingestion:submit'})}",
        "Idempotency-Key": str(local_job_id),
    }
    with TestClient(app) as client:
        app.state.database = sqlite_db
        accepted = client.post("/internal/v1/ingestion-jobs", json=request, headers=submit_headers)
        assert accepted.status_code == 202
        remote_job_id = accepted.json()["job_id"]
        document_http = httpx.AsyncClient(transport=httpx.MockTransport(file_handler))
        try:
            result = client.portal.call(
                process_next_ingestion_job,
                sqlite_db,
                app.state.runtime,
                settings,
                document_http,
                correlation_id,
            )
        finally:
            client.portal.call(document_http.aclose)
        assert result == {
            "ingestion_completed": 1,
            "ingestion_failed": 0,
            "ingestion_retried": 0,
        }
        with sqlite_db.SessionLocal() as session:
            indexed = session.get(IndexedDocumentVersion, version_id)
            assert indexed is not None and indexed.status == IndexStatus.READY
        status_headers = {
            "Authorization": f"Bearer {service_auth.token('document', {'ai:ingestion:status'})}"
        }
        status = client.get(
            f"/internal/v1/ingestion-jobs/{remote_job_id}?local_job_id={local_job_id}",
            headers=status_headers,
        )
        assert status.status_code == 200
        assert status.json()["status"] == "SUCCEEDED"
        assert status.json()["index_ready"] is True
        assert status.json()["index_ref"] == str(indexed.corpus_generation_id)


def test_ingestion_worker_checksum_mismatch_fails_without_ready_index(
    service_auth, sqlite_db, caplog
):
    settings = service_auth.settings(
        ai_database_url=None,
        document_api_url="http://document.test",
    )
    app = create_app(settings)
    local_job_id, document_id, version_id = uuid4(), uuid4(), uuid4()
    source_bytes = b"text whose digest will not match"
    correlation_id = str(uuid4())
    payload = {
        "local_job_id": str(local_job_id),
        "document_id": str(document_id),
        "version_id": str(version_id),
        "file_url": f"http://document.test/internal/v1/versions/{version_id}/file",
        "file_headers": {"X-Ingestion-Job-ID": str(local_job_id)},
    }

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=source_bytes,
            headers={
                "Content-Type": "text/plain",
                "Content-Length": str(len(source_bytes)),
                "X-Content-SHA256": "0" * 64,
                "X-Correlation-ID": correlation_id,
            },
        )

    with TestClient(app) as client:
        app.state.database = sqlite_db
        accepted = client.post(
            "/internal/v1/ingestion-jobs",
            json=payload,
            headers={
                "Authorization": f"Bearer {service_auth.token('document', {'ai:ingestion:submit'})}",
                "Idempotency-Key": str(local_job_id),
            },
        )
        remote_id = accepted.json()["job_id"]
        document_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            counts = client.portal.call(
                process_next_ingestion_job,
                sqlite_db,
                app.state.runtime,
                settings,
                document_http,
                correlation_id,
            )
        finally:
            client.portal.call(document_http.aclose)
        assert counts["ingestion_failed"] == 1
        assert "ingestion_source_checksum_rejected" in caplog.messages
        with sqlite_db.SessionLocal() as session:
            row = session.get(IngestionJob, UUID(remote_id))
            assert row.status.value == "FAILED"
            assert row.index_ref is None
            assert session.get(IndexedDocumentVersion, version_id) is None


@pytest.mark.parametrize(
    ("failing_stage", "expected_event"),
    [
        ("source", "ingestion_source_dependency_retry"),
        ("index", "ingestion_index_dependency_retry"),
    ],
)
def test_ingestion_worker_logs_stage_specific_dependency_retry_without_source_data(
    service_auth, sqlite_db, monkeypatch, caplog, failing_stage, expected_event
):
    settings = service_auth.settings(
        ai_database_url=None,
        document_api_url="http://document.test",
    )
    app = create_app(settings)
    local_job_id, document_id, version_id = uuid4(), uuid4(), uuid4()
    payload = {
        "local_job_id": str(local_job_id),
        "document_id": str(document_id),
        "version_id": str(version_id),
        "file_url": f"http://document.test/internal/v1/versions/{version_id}/file",
        "file_headers": {"X-Ingestion-Job-ID": str(local_job_id)},
    }

    async def dependency_unavailable(*_args, **_kwargs):
        raise AppError(503)

    async def parsed(*_args, **_kwargs):
        return {"schema_version": "idp-canonical-1", "pages": []}

    monkeypatch.setattr(
        "app.modules.indexing.ingestion._download_and_parse",
        dependency_unavailable if failing_stage == "source" else parsed,
    )
    monkeypatch.setattr(
        "app.modules.indexing.ingestion.build_and_publish_version",
        dependency_unavailable,
    )
    caplog.set_level("WARNING", logger="app.ai")

    with TestClient(app) as client:
        app.state.database = sqlite_db
        accepted = client.post(
            "/internal/v1/ingestion-jobs",
            json=payload,
            headers={
                "Authorization": f"Bearer {service_auth.token('document', {'ai:ingestion:submit'})}",
                "Idempotency-Key": str(local_job_id),
            },
        )
        remote_id = UUID(accepted.json()["job_id"])
        document_http = httpx.AsyncClient()
        try:
            counts = client.portal.call(
                process_next_ingestion_job,
                sqlite_db,
                app.state.runtime,
                settings,
                document_http,
                str(uuid4()),
            )
        finally:
            client.portal.call(document_http.aclose)

    assert counts["ingestion_retried"] == 1
    assert caplog.messages == [expected_event]
    with sqlite_db.SessionLocal() as session:
        row = session.get(IngestionJob, remote_id)
        assert row.status.value == "ACCEPTED"
        assert row.error_code is None


def test_ingestion_worker_restart_releases_only_stale_lease_without_changing_job_identity(
    service_auth, sqlite_db
):
    settings = service_auth.settings(ai_database_url=None, document_api_url="http://document.test")
    app = create_app(settings)
    local_job_id, document_id, version_id = uuid4(), uuid4(), uuid4()
    payload = {
        "local_job_id": str(local_job_id),
        "document_id": str(document_id),
        "version_id": str(version_id),
        "file_url": f"http://document.test/internal/v1/versions/{version_id}/file",
        "file_headers": {"X-Ingestion-Job-ID": str(local_job_id)},
    }
    with TestClient(app) as client:
        app.state.database = sqlite_db
        accepted = client.post(
            "/internal/v1/ingestion-jobs",
            json=payload,
            headers={
                "Authorization": f"Bearer {service_auth.token('document', {'ai:ingestion:submit'})}",
                "Idempotency-Key": str(local_job_id),
            },
        )
        remote_id = UUID(accepted.json()["job_id"])
        run_id = uuid4()
        with sqlite_db.SessionLocal.begin() as session:
            row = session.get(IngestionJob, remote_id)
            row.status = row.status.__class__.PROCESSING
            row.run_id = run_id
            row.heartbeat_at = datetime.now(UTC) - timedelta(hours=1)
        assert recover_stale_ingestion_jobs(sqlite_db, stale_after_seconds=60) == 1
        with sqlite_db.SessionLocal() as session:
            recovered = session.get(IngestionJob, remote_id)
            assert recovered.status.value == "ACCEPTED"
            assert recovered.run_id is None
            assert recovered.local_job_id == local_job_id
            assert recovered.idempotency_key == str(local_job_id)


def test_stale_ingestion_worker_cannot_publish_or_complete_reclaimed_job(sqlite_db):
    local_id, document_id, version_id = uuid4(), uuid4(), uuid4()
    job_id, current_run_id = uuid4(), uuid4()
    with sqlite_db.SessionLocal.begin() as session:
        session.add(
            IngestionJob(
                id=job_id,
                local_job_id=local_id,
                document_id=document_id,
                version_id=version_id,
                idempotency_key=str(local_id),
                file_url=f"http://document.test/internal/v1/versions/{version_id}/file",
                file_headers={"X-Ingestion-Job-ID": str(local_id)},
                status=IngestionJobStatus.PROCESSING,
                run_id=current_run_id,
            )
        )

    with pytest.raises(AppError) as error, sqlite_db.SessionLocal.begin() as session:
        _complete_ingestion_fence(session, (job_id, uuid4()), "stale-generation")
    assert error.value.status_code == 409
    with sqlite_db.SessionLocal() as session:
        row = session.get(IngestionJob, job_id)
        assert row is not None
        assert row.status == IngestionJobStatus.PROCESSING
        assert row.run_id == current_run_id
        assert row.index_ref is None
