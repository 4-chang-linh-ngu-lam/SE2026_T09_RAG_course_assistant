"""Bounded scaling recommendations; external controllers decide whether to act."""

from __future__ import annotations

from collections.abc import Iterable


class ScalingAdvisor:
    """Advisory-only worker count recommender bounded by downstream saturation."""

    def __init__(
        self,
        *,
        min_workers: int = 1,
        max_workers: int = 4,
        queue_age_scale_up_seconds: float = 300.0,
        queue_age_scale_down_seconds: float = 30.0,
        saturation_retry_ratio: float = 0.15,
        saturation_p95_seconds: float = 60.0,
    ):
        if min_workers < 1 or max_workers < min_workers:
            raise ValueError("invalid worker bounds for ScalingAdvisor")
        if queue_age_scale_up_seconds <= 0 or queue_age_scale_down_seconds < 0:
            raise ValueError("invalid queue age thresholds for ScalingAdvisor")
        if not 0.0 <= saturation_retry_ratio <= 1.0 or saturation_p95_seconds <= 0:
            raise ValueError("invalid saturation thresholds for ScalingAdvisor")
        self.min_workers = int(min_workers)
        self.max_workers = int(max_workers)
        self.queue_age_scale_up_seconds = float(queue_age_scale_up_seconds)
        self.queue_age_scale_down_seconds = float(queue_age_scale_down_seconds)
        self.saturation_retry_ratio = float(saturation_retry_ratio)
        self.saturation_p95_seconds = float(saturation_p95_seconds)

    def recommend(
        self,
        *,
        current_workers: int,
        oldest_queued_seconds: float,
        queued_jobs: int = 0,
        retry_ratio: float = 0.0,
        stage_p95_seconds: float = 0.0,
        active_alerts: Iterable[dict | str] = (),
    ) -> dict:
        if current_workers < 0:
            raise ValueError("current_workers must be non-negative")
        if oldest_queued_seconds < 0 or queued_jobs < 0 or stage_p95_seconds < 0:
            raise ValueError("queue and latency signals must be non-negative")
        if not 0.0 <= retry_ratio <= 1.0:
            raise ValueError("retry_ratio must be between 0.0 and 1.0")

        alert_codes = {
            (str(item.get("code", "")) if isinstance(item, dict) else str(item)).upper()
            for item in active_alerts
        }
        alert_severities = {
            str(item.get("severity", "")).lower()
            for item in active_alerts
            if isinstance(item, dict)
        }
        saturated = (
            retry_ratio >= self.saturation_retry_ratio
            or stage_p95_seconds >= self.saturation_p95_seconds
            or "critical" in alert_severities
            or "RETRY_STORM" in alert_codes
            or "CIRCUIT_BREAKER_OPEN" in alert_codes
        )

        clamped = min(self.max_workers, max(self.min_workers, int(current_workers)))
        if saturated:
            target = clamped
            action = "hold_saturated"
            reason = "DOWNSTREAM_SATURATED"
        elif (
            oldest_queued_seconds >= self.queue_age_scale_up_seconds
            and queued_jobs > 0
            and clamped < self.max_workers
        ):
            target = clamped + 1
            action = "scale_up"
            reason = "QUEUE_AGE_HIGH"
        elif (
            queued_jobs == 0
            and oldest_queued_seconds <= self.queue_age_scale_down_seconds
            and clamped > self.min_workers
        ):
            target = clamped - 1
            action = "scale_down"
            reason = "IDLE"
        else:
            target = clamped
            action = "hold"
            reason = "STABLE"

        return {
            "current_workers": int(current_workers),
            "recommended_workers": target,
            "action": action,
            "reason": reason,
            "saturated": saturated,
            "automatic_action": False,
        }
