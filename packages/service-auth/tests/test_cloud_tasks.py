import pytest
from lumi_service_auth.cloud_tasks import (
    JobTarget,
    TaskDispatchError,
    dispatch_cycle_id,
    enqueue_job,
)


class FakeClient:
    def __init__(self, error=None):
        self.requests = []
        self.error = error

    def create_task(self, *, request, timeout):
        self.requests.append((request, timeout))
        if self.error:
            raise self.error


@pytest.fixture
def target():
    return JobTarget(
        project="lumi-testing",
        region="asia-southeast1",
        queue="worker-queue",
        job="lumi-mvp-document-worker",
        invoker_service_account="worker-invoker@lumi-testing.iam.gserviceaccount.com",
    )


def test_dispatch_uses_iam_authorized_bounded_job_and_stable_identity(target):
    client = FakeClient()
    first = enqueue_job(client, target, operation_id="event-1", dispatch_attempt=0)
    second = enqueue_job(client, target, operation_id="event-1", dispatch_attempt=0)
    third = enqueue_job(client, target, operation_id="event-1", dispatch_attempt=1)
    assert first == second and third != first
    task = client.requests[0][0]["task"]
    assert task["http_request"]["url"].endswith("/jobs/lumi-mvp-document-worker:run")
    assert (
        task["http_request"]["oauth_token"]["service_account_email"]
        == target.invoker_service_account
    )
    assert task["http_request"]["body"] == b"{}"
    assert client.requests[0][1] == 5


def test_ambiguous_enqueue_is_not_treated_as_completed(target):
    client = FakeClient(TimeoutError("network failure"))
    with pytest.raises(TaskDispatchError, match="requires reconciliation"):
        enqueue_job(client, target, operation_id="event-1", dispatch_attempt=0)


def test_invalid_target_and_attempt_are_rejected_before_dispatch(target):
    with pytest.raises(ValueError):
        JobTarget("lumi-testing", "asia-southeast1", "queue", "job", "x@evil.example")
    client = FakeClient()
    with pytest.raises(ValueError):
        enqueue_job(client, target, operation_id="event-1", dispatch_attempt=-1)
    assert not client.requests


def test_request_is_accepted_by_google_cloud_tasks_protobuf(target):
    tasks = pytest.importorskip("google.cloud.tasks_v2")
    client = FakeClient()
    enqueue_job(client, target, operation_id="event-1", dispatch_attempt=0)
    message = tasks.CreateTaskRequest(client.requests[0][0])
    assert message.task.http_request.http_method == tasks.HttpMethod.POST
    assert (
        message.task.http_request.oauth_token.scope
        == "https://www.googleapis.com/auth/cloud-platform"
    )


def test_scheduled_task_keeps_aware_deadline_and_rejects_naive(target):
    from datetime import UTC, datetime

    tasks = pytest.importorskip("google.cloud.tasks_v2")
    client = FakeClient()
    deadline = datetime(2030, 1, 1, tzinfo=UTC)
    enqueue_job(client, target, operation_id="deadline", dispatch_attempt=0, schedule_time=deadline)
    message = tasks.CreateTaskRequest(client.requests[0][0])
    assert message.task.schedule_time == deadline
    with pytest.raises(ValueError, match="timezone-aware"):
        enqueue_job(
            client,
            target,
            operation_id="deadline",
            dispatch_attempt=0,
            schedule_time=datetime(2030, 1, 1),
        )


def test_dispatch_cycle_id_is_stable_within_hour_and_advances_next_hour():
    from datetime import UTC, datetime, timedelta

    start = datetime(2026, 12, 5, 10, 15, tzinfo=UTC)
    assert dispatch_cycle_id(start) == dispatch_cycle_id(start + timedelta(minutes=42))
    assert dispatch_cycle_id(start + timedelta(hours=1)) != dispatch_cycle_id(start)
    with pytest.raises(ValueError, match="timezone-aware"):
        dispatch_cycle_id(datetime(2026, 12, 5, 10, 15))
