from __future__ import annotations

from services.rag.ingestion.loadgen import summarize


def test_load_summary_reports_failures_coverage_and_estimated_cost():
    rows = [
        {
            "document_type": "markdown",
            "status": "SUCCEEDED",
            "source_bytes": 100,
            "queue_seconds": 1.0,
            "upload_to_published_seconds": 4.0,
            "total_seconds": 3.0,
            "stage_seconds": {"idp_seconds": 1.0},
        },
        {
            "document_type": "markdown",
            "status": "FAILED",
            "source_bytes": 200,
            "queue_seconds": 2.0,
            "upload_to_published_seconds": None,
            "total_seconds": 2.0,
            "stage_seconds": {"idp_seconds": 0.5},
        },
    ]

    report = summarize(rows, compute_rate=0.01, storage_rate=0.02)["markdown"]

    assert report["failure_rate"] == 0.5
    assert report["coverage"] == 0.5
    assert report["upload_to_published_seconds"]["p50"] == 4.0
    assert report["queue_seconds"]["p95"] == 1.95
    assert report["stage_seconds"]["idp_seconds"] == 1.5
    assert report["estimated_compute_cost_usd"] == 0.05
    assert report["cost_is_estimate"] is True
