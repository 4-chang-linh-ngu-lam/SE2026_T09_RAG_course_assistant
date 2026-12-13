from __future__ import annotations

from services.rag.worker.scaling_advisor import ScalingAdvisor


def test_scaling_advisor_uses_queue_age_and_downstream_saturation():
    advisor = ScalingAdvisor(minimum=1, maximum=2, queue_age_seconds=300)
    scale_up = advisor.recommend(
        current_workers=1, oldest_queued_seconds=301, downstream_saturation=0.4
    )
    assert scale_up["recommended_workers"] == 2
    assert scale_up["reason"] == "QUEUE_AGE_HIGH"
    assert scale_up["automatic_action"] is False
    saturated = advisor.recommend(
        current_workers=2, oldest_queued_seconds=1000, downstream_saturation=0.9
    )
    assert saturated["recommended_workers"] == 1
    assert saturated["reason"] == "DOWNSTREAM_SATURATED"


def test_scaling_advisor_reduces_only_idle_workers():
    advisor = ScalingAdvisor(minimum=1, maximum=2)
    assert (
        advisor.recommend(
            current_workers=2, oldest_queued_seconds=0, downstream_saturation=0.2
        )["recommended_workers"]
        == 1
    )
    assert (
        advisor.recommend(
            current_workers=1, oldest_queued_seconds=10, downstream_saturation=0.2
        )["recommended_workers"]
        == 1
    )
