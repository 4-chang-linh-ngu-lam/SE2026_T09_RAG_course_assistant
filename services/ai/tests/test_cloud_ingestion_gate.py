from types import SimpleNamespace

import pytest

from app.modules.indexing import ingestion


@pytest.mark.anyio
async def test_cloud_ingestion_stays_pending_without_running_local_ocr(monkeypatch):
    def unexpected_claim(*args):
        raise AssertionError("Cloud ingestion must not claim or run local OCR")

    monkeypatch.setattr(ingestion, "_claim_next", unexpected_claim)
    result = await ingestion.process_next_ingestion_job(
        database=None,
        runtime=None,
        settings=SimpleNamespace(cloud_run_iam_auth_enabled=True),
        client=None,
        correlation_id="test",
    )
    assert result == {
        "ingestion_completed": 0,
        "ingestion_failed": 0,
        "ingestion_retried": 0,
        "ingestion_blocked": 1,
    }
