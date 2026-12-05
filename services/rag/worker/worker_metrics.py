"""Thread-safe operational metrics for worker loops."""

from __future__ import annotations

import math
import threading


class WorkerMetrics:
    def __init__(
        self, *, queue_age_threshold: float = 300, retry_ratio_threshold: float = 0.2
    ):
        self.lock = threading.Lock()
        self.events = {}
        self.durations = {}
        self.gauges = {}
        self.queue_age_threshold = queue_age_threshold
        self.retry_ratio_threshold = retry_ratio_threshold

    def record(
        self, event: str, *, seconds: float = 0.0, stage: str = "job", count: int = 1
    ) -> None:
        with self.lock:
            self.events[event] = self.events.get(event, 0) + count
            self.durations.setdefault(stage, []).append(max(0.0, seconds))

    def set_gauge(self, name: str, value: float) -> None:
        value = float(value)
        if not math.isfinite(value):
            raise ValueError("metric gauge must be finite")
        with self.lock:
            self.gauges[name] = value

    def snapshot(self, repository=None) -> dict:
        counts = repository.counts() if repository else {}
        with self.lock:
            durations = {
                stage: {
                    "count": len(values),
                    "p50": _percentile(values, 0.5),
                    "p95": _percentile(values, 0.95),
                    "max": max(values),
                }
                for stage, values in self.durations.items()
                if values
            }
            events = dict(self.events)
            gauges = dict(self.gauges)
        statuses = counts.get("by_status", {})
        terminal = sum(
            statuses.get(status, 0)
            for status in ("SUCCEEDED", "FAILED", "NEEDS_REVIEW")
        )
        coverage = statuses.get("SUCCEEDED", 0) / terminal if terminal else 1.0
        attempts = sum(
            events.get(event, 0) for event in ("succeeded", "failed", "retry_scheduled")
        )
        retry_ratio = events.get("retry_scheduled", 0) / attempts if attempts else 0.0
        gauges["index_coverage"] = coverage
        gauges["retry_ratio"] = retry_ratio
        alerts = []
        for code, current, threshold, severity in (
            (
                "QUEUE_AGE",
                counts.get("oldest_queued_seconds", 0),
                self.queue_age_threshold,
                "warning",
            ),
            ("LEASE_EXPIRY", events.get("lease_reclaimed", 0), 0, "warning"),
            ("RETRY_STORM", retry_ratio, self.retry_ratio_threshold, "warning"),
            ("MISSING_ARTIFACTS", gauges.get("missing_artifacts", 0), 0, "critical"),
            ("INCOMPLETE_COVERAGE", coverage, 1, "critical"),
        ):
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
                        "current": current,
                        "threshold": threshold,
                    }
                )
        return {
            "events": events,
            "durations": durations,
            "gauges": gauges,
            "alerts": alerts,
            **counts,
        }


def _percentile(values: list[float], quantile: float) -> float:
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * quantile
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)
