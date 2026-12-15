from types import SimpleNamespace
from uuid import uuid4

import pytest
from lumi_service_auth.cloud_tasks import TaskDispatchError

from app.modules.indexing.ingestion_models import IngestionJob
from app.runtime import task_dispatch
from app.runtime.task_dispatch import (
    AICloudTasksSettings,
    dispatch_ingestion,
    install_ingestion_wakeup_hooks,
    reconcile_due_ingestion,
)


def settings(*, enabled: bool = True) -> AICloudTasksSettings:
    return AICloudTasksSettings(
        enabled=enabled,
        project="lumi-mvp-se2026-20261205",
        region="asia-southeast1",
        queue="lumi-mvp-ai-tasks",
        worker_job="lumi-mvp-ai-worker",
        invoker_service_account="lumi-mvp-ai@lumi-mvp-se2026-20261205.iam.gserviceaccount.com",
    )


class FakeTasksClient:
    def __init__(self, *, fail: bool = False):
        self.requests = []
        self.fail = fail
        self.transport = self
        self.closed = False

    def create_task(self, *, request, timeout):
        self.requests.append((request, timeout))
        if self.fail:
            raise RuntimeError("enqueue unavailable")

    def close(self):
        self.closed = True


def test_dispatch_ingestion_uses_stable_operation_identity(monkeypatch):
    client = FakeTasksClient()
    monkeypatch.setattr(task_dispatch, "create_cloud_tasks_client", lambda: client)
    job_id = uuid4()

    dispatch_ingestion(settings(), job_id, attempt=0)
    dispatch_ingestion(settings(), job_id, attempt=0)

    first = client.requests[0][0]["task"]
    second = client.requests[1][0]["task"]
    assert first["name"] == second["name"]
    assert first["http_request"]["url"].endswith("/jobs/lumi-mvp-ai-worker:run")
    assert first["http_request"]["oauth_token"]["service_account_email"] == (
        settings().invoker_service_account
    )
    assert client.closed is True


def test_new_ingestion_dispatch_happens_only_after_commit(monkeypatch):
    listeners = {}
    dispatched = []
    monkeypatch.setattr(
        task_dispatch.event,
        "listen",
        lambda _factory, name, callback: listeners.__setitem__(name, callback),
    )
    monkeypatch.setattr(
        task_dispatch,
        "dispatch_ingestion",
        lambda configuration, job_id, *, attempt: dispatched.append((job_id, attempt)),
    )
    install_ingestion_wakeup_hooks(object(), settings())

    job_id = uuid4()

    session = SimpleNamespace(
        new=[IngestionJob(id=job_id)], info={}, in_nested_transaction=lambda: False
    )
    listeners["after_flush"](session, None)
    assert dispatched == []
    listeners["after_commit"](session)
    assert dispatched == [(job_id, 0)]


def test_rollback_discards_pending_wakeup(monkeypatch):
    listeners = {}
    dispatched = []
    monkeypatch.setattr(
        task_dispatch.event,
        "listen",
        lambda _factory, name, callback: listeners.__setitem__(name, callback),
    )
    monkeypatch.setattr(
        task_dispatch,
        "dispatch_ingestion",
        lambda *args, **kwargs: dispatched.append(args),
    )
    install_ingestion_wakeup_hooks(object(), settings())

    session = SimpleNamespace(
        new=[IngestionJob(id=uuid4())], info={}, in_nested_transaction=lambda: False
    )
    listeners["after_flush"](session, None)
    listeners["after_rollback"](session)
    listeners["after_commit"](session)
    assert dispatched == []


def test_reconcile_dispatches_bounded_due_jobs_and_reports_unconfirmed(monkeypatch):
    job_ids = [uuid4(), uuid4()]
    attempts = []

    class Rows:
        @staticmethod
        def all():
            return job_ids

    class FakeSession:
        @staticmethod
        def scalars(_query):
            return Rows()

    def dispatch(_configuration, job_id, *, attempt):
        attempts.append((job_id, attempt))
        if job_id == job_ids[1]:
            raise TaskDispatchError("enqueue outcome unknown")

    monkeypatch.setattr(task_dispatch, "dispatch_ingestion", dispatch)

    result = reconcile_due_ingestion(
        FakeSession(), settings(), attempt=7, stale_after_seconds=300, limit=2
    )

    assert result == (1, 1)
    assert attempts == [(job_ids[0], 7), (job_ids[1], 7)]


def test_reconcile_rejects_invalid_limits_and_disabled_dispatch():
    class FakeSession:
        @staticmethod
        def scalars(_query):
            raise AssertionError("invalid configuration must fail before querying")

    with pytest.raises(ValueError, match="invalid reconciliation limit"):
        reconcile_due_ingestion(
            FakeSession(), settings(), attempt=1, stale_after_seconds=300, limit=0
        )
    with pytest.raises(RuntimeError, match="disabled"):
        reconcile_due_ingestion(
            FakeSession(), settings(enabled=False), attempt=1, stale_after_seconds=300
        )
