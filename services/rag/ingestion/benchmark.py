"""Small reproducible SLO and cost measurements for the ingestion pipeline."""

from __future__ import annotations

import math
import time

STAGE_METRICS = (
    "raw_upload_seconds",
    "idp_seconds",
    "canonical_upload_seconds",
    "indexing_seconds",
    "publication_seconds",
    "total_seconds",
)


def percentile(values: list[float], quantile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * quantile
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def summarize(
    results: list[dict],
    *,
    elapsed_seconds: float,
    compute_cost_per_second_usd: float | None = None,
    storage_cost_per_gb_month_usd: float | None = None,
    slo_seconds: float | None = None,
) -> dict:
    if not results:
        raise ValueError("benchmark requires at least one result")
    durations = [result["metrics"]["total_seconds"] for result in results]
    storage_bytes = sum(
        result["metrics"]["raw_bytes"]
        + result["metrics"]["canonical_bytes"]
        + result["metrics"]["corpus_bytes"]
        for result in results
    )
    summary = {
        "documents": len(results),
        "input_bytes": sum(result["metrics"]["raw_bytes"] for result in results),
        "canonical_bytes": sum(
            result["metrics"]["canonical_bytes"] for result in results
        ),
        "corpus_bytes": sum(result["metrics"]["corpus_bytes"] for result in results),
        "storage_bytes": storage_bytes,
        "chunks": sum(result["metrics"]["eligible_children"] for result in results),
        "elapsed_seconds": elapsed_seconds,
        "documents_per_second": len(results) / elapsed_seconds
        if elapsed_seconds
        else None,
        "semantic_quality": False,
        "compute_cost_per_second_usd": compute_cost_per_second_usd,
        "storage_cost_per_gb_month_usd": storage_cost_per_gb_month_usd,
        "estimated_compute_cost_usd": (
            elapsed_seconds * compute_cost_per_second_usd
            if compute_cost_per_second_usd is not None
            else None
        ),
        "estimated_storage_monthly_usd": (
            storage_bytes / (1024**3) * storage_cost_per_gb_month_usd
            if storage_cost_per_gb_month_usd is not None
            else None
        ),
    }
    for metric in STAGE_METRICS:
        values = [result["metrics"][metric] for result in results]
        summary[metric] = {
            "p50": percentile(values, 0.50),
            "p95": percentile(values, 0.95),
            "max": max(values),
        }
    summary["slo"] = {
        "target_seconds": slo_seconds,
        "all_within_target": (
            all(value <= slo_seconds for value in durations)
            if slo_seconds is not None
            else None
        ),
    }
    return summary


class BenchmarkRunner:
    def run(self, pipeline, payloads: list[tuple[str, bytes]], **options) -> dict:
        if not payloads:
            raise ValueError("benchmark payloads cannot be empty")
        started = time.perf_counter()
        results = []
        for item in payloads:
            filename, payload, document_id = item if len(item) == 3 else (*item, None)
            result = pipeline.upload(filename, payload, document_id=document_id)
            if result["status"] != "PUBLISHED":
                raise RuntimeError(
                    f"benchmark input was not published: {result['status']}"
                )
            metrics = {**result["metrics"], "raw_bytes": len(payload)}
            results.append({**result, "metrics": metrics})
        return summarize(
            results, elapsed_seconds=time.perf_counter() - started, **options
        )
