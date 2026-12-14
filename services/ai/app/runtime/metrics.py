"""Zero-PII runtime metrics, Prometheus text exposition, and alert evaluation for AI service."""

from __future__ import annotations

import math
from collections import deque
from datetime import UTC, datetime
from threading import Lock
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse
from rag.worker.scaling_advisor import ScalingAdvisor
from sqlalchemy import func, select

from app.common.auth import verify_internal_service_key
from app.common.errors import ErrorEnvelope
from app.modules.indexing.models import (
    DocumentIndexingRun,
    GenerationStatus,
    IndexedDocumentVersion,
    IndexingRunStatus,
    IndexStatus,
    RetrievalGeneration,
)

_ALLOWED_EVENTS = frozenset(
    {
        "index_succeeded",
        "index_failed",
        "index_retry_scheduled",
        "lease_reclaimed",
        "delete_completed",
        "gc_removed",
        "other",
    }
)
_ALLOWED_STAGES = frozenset(
    {
        "index_build",
        "index_step",
        "index_gc",
        "reconcile",
        "delete",
        "other",
    }
)
_ALLOWED_GAUGES = frozenset(
    {
        "missing_artifacts",
        "orphan_artifacts",
        "index_coverage",
        "retry_ratio",
        "oldest_queued_seconds",
    }
)
_ALLOWED_CACHE_OUTCOMES = frozenset({"hit", "miss"})
_ALLOWED_QUOTA_OUTCOMES = frozenset({"allowed", "rejected"})
_ALLOWED_PREFETCH_OUTCOMES = frozenset({"ok", "skipped", "error"})
_ALLOWED_QUARANTINE_SURFACES = frozenset({"tutor", "quiz"})
_ALLOWED_QUARANTINE_REASONS = frozenset(
    {"indirect_prompt_injection_suspected", "invisible_unicode_detected"}
)
_ALLOWED_BREAKER_COMPONENTS = ("embedding", "llm", "reranker")
_ALERT_DEFINITIONS = (
    ("QUEUE_AGE", "warning"),
    ("LEASE_EXPIRY", "warning"),
    ("RETRY_STORM", "warning"),
    ("MISSING_ARTIFACTS", "critical"),
    ("INCOMPLETE_COVERAGE", "critical"),
    ("CIRCUIT_BREAKER_OPEN", "critical"),
)


def _bucket(value: str | None, allowed: frozenset[str], default: str = "other") -> str:
    if not value:
        return default
    cleaned = str(value).strip().lower()
    return cleaned if cleaned in allowed else default


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _percentile(values: list[float], quantile: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * quantile
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _prom_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _prom_labels(labels: dict[str, str]) -> str:
    if not labels:
        return ""
    parts = [f'{key}="{_prom_escape(str(val))}"' for key, val in sorted(labels.items())]
    return "{" + ",".join(parts) + "}"


class AiRuntimeMetrics:
    """Thread-safe zero-PII operational telemetry exported via ``/metrics.prom`` and ``/alerts``."""

    def __init__(
        self,
        *,
        queue_age_threshold: float = 300.0,
        retry_ratio_threshold: float = 0.2,
        window_size: int = 500,
    ):
        self._lock = Lock()
        self.queue_age_threshold = float(queue_age_threshold)
        self.retry_ratio_threshold = float(retry_ratio_threshold)
        self._window_size = max(1, int(window_size))
        self._advisor = ScalingAdvisor(queue_age_scale_up_seconds=self.queue_age_threshold)
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._events: dict[str, int] = {}
            self._durations: dict[str, deque[float]] = {}
            self._gauges: dict[str, float] = {}
            self._cache_requests: dict[str, int] = {"hit": 0, "miss": 0}
            self._quota_decisions: dict[str, int] = {"allowed": 0, "rejected": 0}
            self._qdrant_prefetch: dict[str, int] = {"ok": 0, "skipped": 0, "error": 0}
            self._evidence_quarantined: dict[tuple[str, str], int] = {}

    def record_event(
        self,
        event: str,
        *,
        stage: str | None = None,
        seconds: float | None = None,
        count: int = 1,
    ) -> None:
        event_key = _bucket(event, _ALLOWED_EVENTS)
        stage_key = _bucket(stage, _ALLOWED_STAGES) if stage is not None else None
        inc = max(0, int(count))
        with self._lock:
            self._events[event_key] = self._events.get(event_key, 0) + inc
            if stage_key is not None and seconds is not None:
                val = float(seconds)
                if math.isfinite(val):
                    bucket = self._durations.setdefault(
                        stage_key, deque(maxlen=self._window_size)
                    )
                    bucket.append(max(0.0, val))

    def record_cache(self, outcome: str) -> None:
        key = _bucket(outcome, _ALLOWED_CACHE_OUTCOMES, default="miss")
        with self._lock:
            self._cache_requests[key] = self._cache_requests.get(key, 0) + 1

    def record_quota(self, outcome: str) -> None:
        key = _bucket(outcome, _ALLOWED_QUOTA_OUTCOMES, default="allowed")
        with self._lock:
            self._quota_decisions[key] = self._quota_decisions.get(key, 0) + 1

    def record_qdrant_prefetch(self, outcome: str) -> None:
        key = _bucket(outcome, _ALLOWED_PREFETCH_OUTCOMES, default="skipped")
        with self._lock:
            self._qdrant_prefetch[key] = self._qdrant_prefetch.get(key, 0) + 1

    def record_quarantine(self, surface: str, reason: str, count: int = 1) -> None:
        surface_key = _bucket(surface, _ALLOWED_QUARANTINE_SURFACES, default="tutor")
        reason_key = _bucket(
            reason, _ALLOWED_QUARANTINE_REASONS, default="indirect_prompt_injection_suspected"
        )
        inc = max(0, int(count))
        with self._lock:
            self._evidence_quarantined[(surface_key, reason_key)] = (
                self._evidence_quarantined.get((surface_key, reason_key), 0) + inc
            )

    def set_gauge(self, name: str, value: float) -> None:
        cleaned = str(name).strip().lower()
        if cleaned not in _ALLOWED_GAUGES:
            raise ValueError(f"unsupported metric gauge: {name}")
        num = float(value)
        if not math.isfinite(num):
            raise ValueError("metric gauge must be finite")
        with self._lock:
            self._gauges[cleaned] = num

    def _read_db_counts(self, database: Any) -> dict[str, Any]:
        if database is None or not hasattr(database, "SessionLocal"):
            return {}
        now = datetime.now(UTC)
        with database.SessionLocal() as session:
            run_rows = session.execute(
                select(DocumentIndexingRun.status, func.count()).group_by(
                    DocumentIndexingRun.status
                )
            ).all()
            jobs_by_status = {
                (status.value if hasattr(status, "value") else str(status)): int(count)
                for status, count in run_rows
            }

            active_gen_id = session.scalar(
                select(RetrievalGeneration.id).where(
                    RetrievalGeneration.status == GenerationStatus.ACTIVE.value
                )
            )
            active_run_counts: dict[str, int] = {}
            if active_gen_id is not None:
                active_rows = session.execute(
                    select(DocumentIndexingRun.status, func.count())
                    .where(DocumentIndexingRun.generation_id == active_gen_id)
                    .group_by(DocumentIndexingRun.status)
                ).all()
                active_run_counts = {
                    (status.value if hasattr(status, "value") else str(status)): int(count)
                    for status, count in active_rows
                }

            version_rows = session.scalars(select(IndexedDocumentVersion)).all()
            ready_versions = 0
            failed_non_deleted_versions = 0
            queued_jobs = 0
            oldest_requested: datetime | None = None
            for row in version_rows:
                if row.status == IndexStatus.READY:
                    ready_versions += 1
                elif row.error_code != "DOCUMENT_DELETED":
                    failed_non_deleted_versions += 1
                if row.build_requested_at is not None:
                    queued_jobs += 1
                    req_dt = _ensure_utc(row.build_requested_at)
                    if req_dt is not None and (
                        oldest_requested is None or req_dt < oldest_requested
                    ):
                        oldest_requested = req_dt

        oldest_queued_seconds = (
            max(0.0, (now - oldest_requested).total_seconds())
            if oldest_requested is not None
            else 0.0
        )

        coverage: float | None = None
        if active_run_counts:
            verified = active_run_counts.get(IndexingRunStatus.VERIFIED.value, 0)
            failed = active_run_counts.get(IndexingRunStatus.FAILED.value, 0)
            if verified + failed > 0:
                coverage = verified / (verified + failed)
        if coverage is None and jobs_by_status:
            verified = jobs_by_status.get(IndexingRunStatus.VERIFIED.value, 0)
            failed = jobs_by_status.get(IndexingRunStatus.FAILED.value, 0)
            if verified + failed > 0:
                coverage = verified / (verified + failed)
        if coverage is None and (ready_versions + failed_non_deleted_versions) > 0:
            coverage = ready_versions / (ready_versions + failed_non_deleted_versions)

        queued_runs = jobs_by_status.get(IndexingRunStatus.RUNNING.value, 0)
        return {
            "jobs_by_status": jobs_by_status,
            "db_coverage": coverage,
            "db_oldest_queued_seconds": oldest_queued_seconds,
            "queued_jobs": queued_jobs + queued_runs,
        }

    def _read_circuit_breakers(self, runtime: Any) -> dict[str, str]:
        states: dict[str, str] = {}
        for name, attr in (
            ("embedding", "_embedding_circuit_breaker"),
            ("llm", "_llm_circuit_breaker"),
            ("reranker", "_reranker_circuit_breaker"),
        ):
            breaker = getattr(runtime, attr, None) if runtime is not None else None
            state = getattr(breaker, "state", "closed")
            states[name] = str(state) if state in {"closed", "open", "half_open"} else "closed"
        return states

    def snapshot(self, database: Any = None, runtime: Any = None) -> dict[str, Any]:
        db_counts = self._read_db_counts(database)
        with self._lock:
            events = dict(self._events)
            raw_gauges = dict(self._gauges)
            durations = {
                stage: {
                    "count": len(vals),
                    "p50": _percentile(list(vals), 0.5),
                    "p95": _percentile(list(vals), 0.95),
                    "max": max(vals),
                }
                for stage, vals in self._durations.items()
                if vals
            }
            cache_requests = dict(self._cache_requests)
            quota_decisions = dict(self._quota_decisions)
            qdrant_prefetch = dict(self._qdrant_prefetch)
            evidence_quarantined = {
                f"{surface}:{reason}": count
                for (surface, reason), count in sorted(self._evidence_quarantined.items())
            }

        db_coverage = db_counts.get("db_coverage")
        coverage = (
            float(db_coverage)
            if db_coverage is not None
            else float(raw_gauges.get("index_coverage", 1.0))
        )
        db_oldest = float(db_counts.get("db_oldest_queued_seconds", 0.0))
        manual_oldest = float(raw_gauges.get("oldest_queued_seconds", 0.0))
        oldest_queued_seconds = max(db_oldest, manual_oldest)

        attempts = (
            events.get("index_succeeded", 0)
            + events.get("index_failed", 0)
            + events.get("index_retry_scheduled", 0)
        )
        retry_ratio = (
            events.get("index_retry_scheduled", 0) / attempts
            if attempts > 0
            else float(raw_gauges.get("retry_ratio", 0.0))
        )
        missing_artifacts = float(raw_gauges.get("missing_artifacts", 0.0))
        orphan_artifacts = float(raw_gauges.get("orphan_artifacts", 0.0))

        gauges = {
            "oldest_queued_seconds": oldest_queued_seconds,
            "index_coverage": coverage,
            "missing_artifacts": missing_artifacts,
            "orphan_artifacts": orphan_artifacts,
            "retry_ratio": retry_ratio,
        }

        breakers = self._read_circuit_breakers(runtime)
        open_breakers = sum(1 for st in breakers.values() if st == "open")

        alerts: list[dict[str, Any]] = []
        checks = (
            ("QUEUE_AGE", oldest_queued_seconds, self.queue_age_threshold, "warning"),
            ("LEASE_EXPIRY", float(events.get("lease_reclaimed", 0)), 0.0, "warning"),
            ("RETRY_STORM", retry_ratio, self.retry_ratio_threshold, "warning"),
            ("MISSING_ARTIFACTS", missing_artifacts, 0.0, "critical"),
            ("INCOMPLETE_COVERAGE", coverage, 1.0, "critical"),
            ("CIRCUIT_BREAKER_OPEN", float(open_breakers), 0.0, "critical"),
        )
        for code, current, threshold, severity in checks:
            active = (
                current < threshold
                if code == "INCOMPLETE_COVERAGE"
                else current > threshold
            )
            if active:
                alerts.append(
                    {
                        "code": code,
                        "severity": severity,
                        "current": round(current, 6),
                        "threshold": threshold,
                    }
                )

        index_p95 = float(durations.get("index_build", {}).get("p95", 0.0))
        queued_jobs = int(db_counts.get("queued_jobs", 0))
        if queued_jobs == 0 and oldest_queued_seconds > 0:
            queued_jobs = 1
        scaling_advisory = self._advisor.recommend(
            current_workers=1,
            oldest_queued_seconds=oldest_queued_seconds,
            queued_jobs=queued_jobs,
            retry_ratio=min(1.0, max(0.0, retry_ratio)),
            stage_p95_seconds=index_p95,
            active_alerts=alerts,
        )

        return {
            "events": events,
            "durations": durations,
            "gauges": gauges,
            "jobs_by_status": db_counts.get("jobs_by_status", {}),
            "circuit_breakers": breakers,
            "cache_requests": cache_requests,
            "quota_decisions": quota_decisions,
            "qdrant_prefetch": qdrant_prefetch,
            "evidence_quarantined": evidence_quarantined,
            "alerts": alerts,
            "scaling_advisory": scaling_advisory,
        }

    def render_prometheus(self, database: Any = None, runtime: Any = None) -> str:
        snap = self.snapshot(database=database, runtime=runtime)
        gauges = snap["gauges"]
        lines = [
            "# HELP rag_oldest_queued_seconds Age in seconds of oldest queued index request.",
            "# TYPE rag_oldest_queued_seconds gauge",
            f"rag_oldest_queued_seconds {gauges['oldest_queued_seconds']:.6f}",
            "# HELP rag_index_coverage Ratio of VERIFIED/READY terminal indexing targets.",
            "# TYPE rag_index_coverage gauge",
            f"rag_index_coverage {gauges['index_coverage']:.6f}",
            "# HELP rag_missing_artifacts Count of referenced index manifests missing from object storage.",
            "# TYPE rag_missing_artifacts gauge",
            f"rag_missing_artifacts {gauges['missing_artifacts']:.6f}",
            "# HELP rag_orphan_artifacts Count of unreferenced orphan S3/Qdrant artifacts detected.",
            "# TYPE rag_orphan_artifacts gauge",
            f"rag_orphan_artifacts {gauges['orphan_artifacts']:.6f}",
            "# HELP rag_retry_ratio Fraction of indexing outcomes resulting in scheduled retries.",
            "# TYPE rag_retry_ratio gauge",
            f"rag_retry_ratio {gauges['retry_ratio']:.6f}",
            "# HELP rag_active_alerts Active runtime alert indicators (1=firing, 0=clear).",
            "# TYPE rag_active_alerts gauge",
        ]
        active_codes = {item["code"] for item in snap["alerts"]}
        for code, severity in _ALERT_DEFINITIONS:
            labels = _prom_labels({"code": code, "severity": severity})
            lines.append(f"rag_active_alerts{labels} {1 if code in active_codes else 0}")

        lines.extend(
            [
                "# HELP rag_jobs_by_status Document indexing runs grouped by status.",
                "# TYPE rag_jobs_by_status gauge",
            ]
        )
        for status in ("RUNNING", "VERIFIED", "FAILED", "DELETED"):
            val = snap["jobs_by_status"].get(status, 0)
            lines.append(f"rag_jobs_by_status{_prom_labels({'status': status})} {int(val)}")

        lines.extend(
            [
                "# HELP rag_worker_events_total Cumulative bounded worker lifecycle events.",
                "# TYPE rag_worker_events_total counter",
            ]
        )
        for event in sorted(snap["events"]):
            labels = _prom_labels({"event": event})
            lines.append(f"rag_worker_events_total{labels} {int(snap['events'][event])}")

        lines.extend(
            [
                "# HELP rag_worker_stage_duration_seconds Sliding window stage duration quantiles.",
                "# TYPE rag_worker_stage_duration_seconds gauge",
            ]
        )
        for stage in sorted(snap["durations"]):
            stats = snap["durations"][stage]
            for quantile in ("0.5", "0.95"):
                key = "p50" if quantile == "0.5" else "p95"
                labels = _prom_labels({"stage": stage, "quantile": quantile})
                lines.append(
                    f"rag_worker_stage_duration_seconds{labels} {stats[key]:.6f}"
                )

        lines.extend(
            [
                "# HELP rag_circuit_breaker_open Upstream serving circuit breaker open state (1=open).",
                "# TYPE rag_circuit_breaker_open gauge",
            ]
        )
        for component in _ALLOWED_BREAKER_COMPONENTS:
            state = snap["circuit_breakers"].get(component, "closed")
            labels = _prom_labels({"component": component})
            lines.append(f"rag_circuit_breaker_open{labels} {1 if state == 'open' else 0}")

        lines.extend(
            [
                "# HELP rag_cache_requests_total Answer cache lookup outcomes.",
                "# TYPE rag_cache_requests_total counter",
            ]
        )
        for outcome in ("hit", "miss"):
            labels = _prom_labels({"outcome": outcome})
            lines.append(
                f"rag_cache_requests_total{labels} {int(snap['cache_requests'].get(outcome, 0))}"
            )

        lines.extend(
            [
                "# HELP rag_quota_decisions_total Quota enforcement outcomes.",
                "# TYPE rag_quota_decisions_total counter",
            ]
        )
        for outcome in ("allowed", "rejected"):
            labels = _prom_labels({"outcome": outcome})
            lines.append(
                f"rag_quota_decisions_total{labels} {int(snap['quota_decisions'].get(outcome, 0))}"
            )

        lines.extend(
            [
                "# HELP rag_qdrant_prefetch_total Request-level Qdrant grouped prefetch outcomes.",
                "# TYPE rag_qdrant_prefetch_total counter",
            ]
        )
        for outcome in ("ok", "skipped", "error"):
            labels = _prom_labels({"outcome": outcome})
            lines.append(
                f"rag_qdrant_prefetch_total{labels} {int(snap['qdrant_prefetch'].get(outcome, 0))}"
            )

        lines.extend(
            [
                "# HELP ai_evidence_quarantined_total Untrusted document evidence quarantined due to injection checks.",
                "# TYPE ai_evidence_quarantined_total counter",
            ]
        )
        for combined, count in snap["evidence_quarantined"].items():
            surface, _, reason = combined.partition(":")
            labels = _prom_labels({"surface": surface, "reason": reason})
            lines.append(f"ai_evidence_quarantined_total{labels} {int(count)}")

        return "\n".join(lines) + "\n"


ops_router = APIRouter(
    tags=["Observability"],
    dependencies=[Depends(verify_internal_service_key)],
    responses={401: {"model": ErrorEnvelope}, 503: {"model": ErrorEnvelope}},
)


def _runtime_metrics(request: Request) -> tuple[Any, Any, AiRuntimeMetrics]:
    database = getattr(request.app.state, "database", None)
    runtime = getattr(request.app.state, "runtime", None)
    metrics = getattr(runtime, "metrics", None)
    if not isinstance(metrics, AiRuntimeMetrics):
        metrics = AiRuntimeMetrics()
    return database, runtime, metrics


@ops_router.get("/metrics.prom")
def prometheus_metrics(request: Request) -> PlainTextResponse:
    """Export zero-PII Prometheus metrics over internal network authentication."""
    database, runtime, metrics = _runtime_metrics(request)
    body = metrics.render_prometheus(database=database, runtime=runtime)
    return PlainTextResponse(body, media_type="text/plain; version=0.0.4; charset=utf-8")


@ops_router.get("/alerts")
def active_alerts(request: Request) -> dict[str, Any]:
    """Export active alerts, circuit breakers, and recommend-only scaling advisory."""
    database, runtime, metrics = _runtime_metrics(request)
    snap = metrics.snapshot(database=database, runtime=runtime)
    return {
        "alerts": snap["alerts"],
        "gauges": snap["gauges"],
        "jobs_by_status": snap["jobs_by_status"],
        "events": snap["events"],
        "durations": snap["durations"],
        "circuit_breakers": snap["circuit_breakers"],
        "scaling_advisory": snap["scaling_advisory"],
    }
