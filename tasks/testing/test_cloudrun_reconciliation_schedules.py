import pytest

from tasks.testing.cloudrun_reconciliation_schedules import DEFAULT_SCHEDULE, command


def test_schedule_is_bounded_and_uses_service_scoped_oauth_identity():
    args = command("learning", "123456789012", "asia-southeast1")
    assert args[args.index("--schedule") + 1] == DEFAULT_SCHEDULE
    assert args[args.index("--max-retry-attempts") + 1] == "0"
    assert args[args.index("--oauth-service-account-email") + 1] == (
        "lumi-mvp-learning-scheduler@lumi-mvp-se2026-20261205.iam.gserviceaccount.com"
    )
    assert "/jobs/lumi-mvp-learning-reconcile:run" in args[args.index("--uri") + 1]


@pytest.mark.parametrize(
    "service,project_number,region,schedule",
    [
        ("production", "123456789012", "asia-southeast1", DEFAULT_SCHEDULE),
        ("learning", "bad", "asia-southeast1", DEFAULT_SCHEDULE),
        ("learning", "123456789012", "bad", DEFAULT_SCHEDULE),
        ("learning", "123456789012", "asia-southeast1", "every minute"),
    ],
)
def test_rejects_non_mvp_reconciliation_targets(service, project_number, region, schedule):
    with pytest.raises(ValueError):
        command(service, project_number, region, schedule)
