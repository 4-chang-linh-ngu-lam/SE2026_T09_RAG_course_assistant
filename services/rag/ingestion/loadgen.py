"""Measure real queued Markdown/PDF ingestion without claiming an SLO."""

from __future__ import annotations

import argparse
import json
import os
import time
import uuid
from collections import defaultdict
from datetime import UTC, datetime

from sqlalchemy import delete

from services.document.metadata import DeletionJob, Document, DocumentVersion
from services.rag.indexing.metadata import DocumentIndexingRun, RetrievalGeneration
from services.rag.indexing.qdrant_store import collection_name
from services.rag.worker.bootstrap import Runtime
from services.rag.worker.job_models import IngestionJob, OperationAudit
from services.rag.worker.logging import configure_worker_logging
from services.rag.worker.worker_metrics import _percentile

from .cli import DeterministicTestEncoder


def _pdf(page_count: int) -> bytes:
    import fitz

    document = fitz.open()
    for page_number in range(page_count):
        page = document.new_page()
        text = (
            f"Lumi digital PDF baseline page {page_number + 1}. "
            "Water boils at 100 degrees Celsius under standard conditions. "
            "This paragraph exercises digital text extraction and indexing. "
        ) * 12
        page.insert_textbox(fitz.Rect(54, 54, 540, 760), text, fontsize=10)
    payload = document.tobytes()
    document.close()
    return payload


def _seconds(start: datetime, end: datetime | None) -> float | None:
    if end is None:
        return None
    if start.tzinfo is None:
        start = start.replace(tzinfo=UTC)
    if end.tzinfo is None:
        end = end.replace(tzinfo=UTC)
    return max(0.0, (end - start).total_seconds())


def _distribution(values: list[float]) -> dict:
    return {
        "p50": _percentile(values, 0.5),
        "p95": _percentile(values, 0.95),
        "max": max(values),
    }


def summarize(rows: list[dict], *, compute_rate=None, storage_rate=None) -> dict:
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["document_type"]].append(row)
    result = {}
    for document_type, values in grouped.items():
        durations = [
            row["upload_to_published_seconds"]
            for row in values
            if row["status"] == "SUCCEEDED"
        ]
        queue = [row["queue_seconds"] for row in values]
        succeeded = len(durations)
        total_bytes = sum(row["source_bytes"] for row in values)
        total_compute = sum(row["total_seconds"] for row in values)
        result[document_type] = {
            "documents": len(values),
            "succeeded": succeeded,
            "failure_rate": 1 - succeeded / len(values),
            "coverage": succeeded / len(values),
            "queue_seconds": _distribution(queue),
            "upload_to_published_seconds": _distribution(durations)
            if durations
            else None,
            "stage_seconds": {
                stage: sum(row["stage_seconds"].get(stage, 0.0) for row in values)
                for stage in (
                    "raw_upload_seconds",
                    "idp_seconds",
                    "canonical_upload_seconds",
                    "corpus_seconds",
                    "indexing_seconds",
                    "publication_seconds",
                )
            },
            "source_bytes": total_bytes,
            "estimated_compute_cost_usd": (
                total_compute * compute_rate if compute_rate is not None else None
            ),
            "estimated_storage_gb_month_usd": (
                total_bytes / 1e9 * storage_rate if storage_rate is not None else None
            ),
            "cost_is_estimate": True,
        }
    return result


def _cleanup(runtime, jobs, tenant_ids):
    document_ids = [job["document_id"] for job in jobs]
    generation_ids = [job["payload"]["generation_id"] for job in jobs]
    with runtime.document_engine.begin() as connection:
        connection.execute(
            delete(OperationAudit).where(OperationAudit.document_id.in_(document_ids))
        )
        connection.execute(
            delete(DeletionJob).where(DeletionJob.document_id.in_(document_ids))
        )
        connection.execute(
            delete(DocumentVersion).where(DocumentVersion.document_id.in_(document_ids))
        )
        connection.execute(delete(Document).where(Document.id.in_(document_ids)))
        connection.execute(
            delete(IngestionJob).where(IngestionJob.document_id.in_(document_ids))
        )
    with runtime.ai_engine.begin() as connection:
        connection.execute(
            delete(DocumentIndexingRun).where(
                DocumentIndexingRun.generation_id.in_(generation_ids)
            )
        )
        connection.execute(
            delete(RetrievalGeneration).where(
                RetrievalGeneration.id.in_(generation_ids)
            )
        )
    for job in jobs:
        for prefix in (
            f"documents/{job['document_id']}/",
            f"ai/corpora/{job['payload']['generation_id']}/",
        ):
            for item in runtime.cleanup_storage.list(prefix):
                runtime.cleanup_storage.delete(item["Key"])
    for tenant_id in tenant_ids:
        for item in runtime.cleanup_storage.list(f"uploads/{tenant_id}/"):
            runtime.cleanup_storage.delete(item["Key"])
    if runtime.qdrant:
        for generation_id in generation_ids:
            name = collection_name(generation_id)
            if runtime.qdrant.collection_exists(name):
                runtime.qdrant.delete_collection(name)


def run_benchmark(args) -> dict:
    configure_worker_logging()
    os.environ.setdefault(
        "DOCUMENT_DATABASE_URL", os.environ.get("DOCUMENT_TEST_DATABASE_URL", "")
    )
    os.environ.setdefault(
        "RAG_DATABASE_URL", os.environ.get("RAG_TEST_DATABASE_URL", "")
    )
    os.environ["RAG_WORKER_CONCURRENCY"] = str(args.workers)
    os.environ["RAG_TENANT_RUNNING_LIMIT"] = str(args.workers)
    os.environ["RAG_GLOBAL_RUNNING_LIMIT"] = str(max(4, args.workers))
    runtime = Runtime(encoder=DeterministicTestEncoder())
    tenant_ids = [uuid.uuid4() for _ in range(args.tenants)]
    jobs = []
    started = time.perf_counter()
    try:
        fixtures = []
        for index in range(args.documents_per_type):
            fixtures.append(
                (
                    "markdown",
                    f"lesson-{index}.md",
                    (
                        "# Bài học về nước\n\nNước sôi ở 100 °C ở điều kiện thường. "
                        * 12
                    ).encode(),
                )
            )
            fixtures.append(
                (
                    "pdf_digital",
                    f"lesson-{index}.pdf",
                    _pdf(args.pdf_pages),
                )
            )
        for index, (document_type, filename, payload) in enumerate(fixtures):
            tenant_id = tenant_ids[index % len(tenant_ids)]
            source_key = f"uploads/{tenant_id}/{uuid.uuid4()}/{filename}"
            runtime.cleanup_storage.put_bytes(source_key, payload)
            job = runtime.enqueue_upload(
                source_key=source_key, tenant_id=str(tenant_id)
            )
            job["document_type"] = document_type
            job["source_bytes"] = len(payload)
            jobs.append(job)
        staging_seconds = time.perf_counter() - started
        runtime.start()
        wall_started = time.perf_counter()
        deadline = wall_started + args.timeout_seconds
        pending = {job["id"] for job in jobs}
        while pending and time.perf_counter() < deadline:
            for job_id in list(pending):
                current = runtime.jobs.get(job_id)
                if current["status"] in {
                    "SUCCEEDED",
                    "FAILED",
                    "NEEDS_REVIEW",
                    "CANCELLED",
                }:
                    pending.remove(job_id)
            if pending:
                time.sleep(0.1)
        if pending:
            raise TimeoutError(f"load benchmark has {len(pending)} unfinished jobs")
        wall_seconds = time.perf_counter() - wall_started
        rows = []
        for job in jobs:
            current = runtime.jobs.get(job["id"])
            result = current.get("result") or {}
            rows.append(
                {
                    "document_type": job["document_type"],
                    "source_bytes": job["source_bytes"],
                    "status": current["status"],
                    "queue_seconds": _seconds(
                        current["created_at"], current["started_at"]
                    )
                    or 0.0,
                    "upload_to_published_seconds": _seconds(
                        current["created_at"], current["finished_at"]
                    ),
                    "total_seconds": result.get("metrics", {}).get(
                        "total_seconds", 0.0
                    ),
                    "stage_seconds": result.get("metrics", {}),
                    "error_code": current["error_code"],
                    "attempts": current["attempts"],
                    "indexing_run_id": result.get("indexing_run_id"),
                }
            )
        return {
            "configuration": {
                "documents_per_type": args.documents_per_type,
                "pdf_pages": args.pdf_pages,
                "workers": args.workers,
                "tenant_running_limit": args.workers,
                "tenants": args.tenants,
                "documents": len(jobs),
            },
            "staging_seconds": staging_seconds,
            "wall_seconds": wall_seconds,
            "throughput_documents_per_second": len(jobs) / wall_seconds,
            "coverage": sum(row["status"] == "SUCCEEDED" for row in rows) / len(rows),
            "index_coverage": sum(bool(row["indexing_run_id"]) for row in rows)
            / len(rows),
            "retry_jobs": sum(row["attempts"] > 1 for row in rows),
            "worker_events": runtime.manager.metrics.snapshot(runtime.jobs)["events"],
            "by_type": summarize(
                rows,
                compute_rate=args.compute_cost_per_second_usd,
                storage_rate=args.storage_cost_per_gb_month_usd,
            ),
            "failures": [
                {"document_type": row["document_type"], "error_code": row["error_code"]}
                for row in rows
                if row["status"] != "SUCCEEDED"
            ],
            "semantic_quality": False,
            "slo_or_production_worker_count_approved": False,
        }
    finally:
        try:
            _cleanup(runtime, jobs, tenant_ids)
        finally:
            runtime.stop()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--documents-per-type", type=int, default=2)
    parser.add_argument("--pdf-pages", type=int, default=2)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--tenants", type=int, default=1)
    parser.add_argument("--timeout-seconds", type=float, default=240)
    parser.add_argument("--compute-cost-per-second-usd", type=float)
    parser.add_argument("--storage-cost-per-gb-month-usd", type=float)
    args = parser.parse_args()
    if (
        args.documents_per_type < 1
        or args.pdf_pages < 1
        or args.workers < 1
        or args.tenants < 1
    ):
        parser.error("documents, pages, workers and tenants must be positive")
    if not os.environ.get("DOCUMENT_TEST_DATABASE_URL") or not os.environ.get(
        "RAG_TEST_DATABASE_URL"
    ):
        parser.error("disposable Document and AI test database URLs are required")
    if not os.environ.get("QDRANT_URL"):
        parser.error("QDRANT_URL is required for full index coverage")
    report = run_benchmark(args)
    print(json.dumps(report, ensure_ascii=False))
    if report["coverage"] < 1 or report["index_coverage"] < 1:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
