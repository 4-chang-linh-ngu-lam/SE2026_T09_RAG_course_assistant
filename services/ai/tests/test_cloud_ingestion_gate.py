from types import SimpleNamespace

import pytest

from app.modules.indexing import ingestion


@pytest.mark.anyio
async def test_cloud_native_document_is_allowed_without_selecting_local_ocr(monkeypatch):
    def unexpected_claim(*args):
        return None

    monkeypatch.setattr(ingestion, "_claim_next", unexpected_claim)
    result = await ingestion.process_next_ingestion_job(
        database=None,
        runtime=None,
        settings=SimpleNamespace(cloud_run_iam_auth_enabled=True, ai_ocr_backend="disabled"),
        client=None,
        correlation_id="test",
    )
    assert result == {
        "ingestion_completed": 0,
        "ingestion_failed": 0,
        "ingestion_retried": 0,
    }


@pytest.mark.anyio
async def test_cloud_ingestion_stays_pending_when_approved_external_ocr_is_unavailable(monkeypatch):
    class Runtime:
        def external_ocr_backend(self):
            from app.common.errors import AppError

            raise AppError(503)

    monkeypatch.setattr(
        ingestion, "_claim_next", lambda *_: (_ for _ in ()).throw(AssertionError("claim must not happen"))
    )
    result = await ingestion.process_next_ingestion_job(
        database=None,
        runtime=Runtime(),
        settings=SimpleNamespace(cloud_run_iam_auth_enabled=True, ai_ocr_backend="external"),
        client=None,
        correlation_id="test",
    )
    assert result["ingestion_blocked"] == 1
