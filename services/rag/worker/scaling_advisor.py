"""Bounded scaling recommendations; external controllers decide whether to act."""

from __future__ import annotations


class ScalingAdvisor:
    def __init__(
        self, *, minimum: int = 1, maximum: int = 2, queue_age_seconds: float = 300
    ):
        if minimum < 1 or maximum < minimum or queue_age_seconds <= 0:
            raise ValueError("invalid scaling policy")
        self.minimum = minimum
        self.maximum = maximum
        self.queue_age_seconds = queue_age_seconds

    def recommend(
        self,
        *,
        current_workers: int,
        oldest_queued_seconds: float,
        downstream_saturation: float,
    ) -> dict:
        if not self.minimum <= current_workers <= self.maximum:
            raise ValueError("current worker count is outside policy")
        if not 0 <= downstream_saturation <= 1 or oldest_queued_seconds < 0:
            raise ValueError("invalid scaling signals")
        target = current_workers
        reason = "STABLE"
        if downstream_saturation >= 0.85 and current_workers > self.minimum:
            target = current_workers - 1
            reason = "DOWNSTREAM_SATURATED"
        elif (
            downstream_saturation < 0.7
            and oldest_queued_seconds >= self.queue_age_seconds
        ):
            if current_workers < self.maximum:
                target = current_workers + 1
                reason = "QUEUE_AGE_HIGH"
        elif (
            oldest_queued_seconds == 0
            and downstream_saturation < 0.5
            and current_workers > self.minimum
        ):
            target = current_workers - 1
            reason = "IDLE"
        return {
            "current_workers": current_workers,
            "recommended_workers": target,
            "reason": reason,
            "automatic_action": False,
        }
