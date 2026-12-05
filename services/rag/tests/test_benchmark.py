from __future__ import annotations

import pytest

from services.rag.ingestion.benchmark import percentile, summarize


def result(total, raw=100, canonical=50, corpus=25, chunks=4):
    return {
        "metrics": {
            "raw_upload_seconds": 0.1,
            "idp_seconds": 0.2,
            "canonical_upload_seconds": 0.1,
            "indexing_seconds": 0.3,
            "publication_seconds": 0.05,
            "total_seconds": total,
            "raw_bytes": raw,
            "canonical_bytes": canonical,
            "corpus_bytes": corpus,
            "eligible_children": chunks,
        }
    }


def test_percentile_interpolates_and_summary_keeps_cost_optional():
    assert percentile([1, 2, 3, 4], 0.5) == 2.5
    summary = summarize(
        [result(1), result(3)],
        elapsed_seconds=4,
        compute_cost_per_second_usd=0.01,
        storage_cost_per_gb_month_usd=0.02,
        slo_seconds=2,
    )
    assert summary["documents"] == 2
    assert summary["chunks"] == 8
    assert summary["storage_bytes"] == 350
    assert summary["documents_per_second"] == 0.5
    assert summary["estimated_compute_cost_usd"] == 0.04
    assert summary["estimated_storage_monthly_usd"] > 0
    assert summary["slo"] == {"target_seconds": 2, "all_within_target": False}
    assert summary["total_seconds"]["p50"] == 2


def test_summary_does_not_invent_prices_or_slo():
    summary = summarize([result(1)], elapsed_seconds=1)
    assert summary["estimated_compute_cost_usd"] is None
    assert summary["estimated_storage_monthly_usd"] is None
    assert summary["slo"]["all_within_target"] is None
    with pytest.raises(ValueError):
        summarize([], elapsed_seconds=1)
