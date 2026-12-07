import logging
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from lumi_service_auth.cloud_tasks import TaskDispatchError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.modules.indexing.recovery_models import IndexRecoveryJob
from app.runtime.task_dispatch import (
    AICloudTasksSettings,
    _dispatch_failure_event,
    install_ai_wakeup_hooks,
    reconcile_due_ai,
)


def _configuration():
    return AICloudTasksSettings(
        enabled=True,
        project="lumi-testing",
        region="asia-southeast1",
        queue="ai-queue",
        worker_job="ai-worker",
        invoker_service_account="worker@lumi-testing.iam.gserviceaccount.com",
    )


@pytest.fixture
def factory(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'ai-wake.sqlite'}",
        execution_options={"schema_translate_map": {"ai": None}},
    )
    IndexRecoveryJob.__table__.create(engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


def _job():
    return IndexRecoveryJob(
        id=uuid4(), recovery_key=uuid4(), document_id=uuid4(), document_version_id=uuid4(),
        expected_index_ref="v1", target_compatibility_id="profile-v1",
    )


@pytest.mark.parametrize(
    ("code", "error_type", "expected"),
    [
        (403, "PermissionDenied", "ai_task_dispatch_permission_denied"),
        (409, "AlreadyExists", "ai_task_dispatch_conflict"),
        (429, "ResourceExhausted", "ai_task_dispatch_rate_limited"),
        (503, "ServiceUnavailable", "ai_task_dispatch_provider_unavailable"),
        (None, "TransportError", "ai_task_dispatch_unconfirmed"),
    ],
)
def test_task_dispatch_failure_logs_only_safe_category(code, error_type, expected):
    cause_type = type(error_type, (Exception,), {"code": lambda _self: code})
    cause = cause_type()
    error = TaskDispatchError("do not log provider message")
    error.__cause__ = cause
    assert _dispatch_failure_event(error) == expected


def test_ai_recovery_wakeup_only_after_commit(factory, monkeypatch):
    config = _configuration()
    install_ai_wakeup_hooks(factory, config)
    calls = []

    def wake(_config, kind, row_id):
        with factory() as other:
            assert other.get(IndexRecoveryJob, row_id) is not None
        calls.append((kind, row_id))

    monkeypatch.setattr("app.runtime.task_dispatch.dispatch_ai", wake)
    row = _job()
    with factory.begin() as session:
        session.add(row)
        session.flush()
        assert not calls
    assert calls == [("recovery", row.id)]


def test_ai_wakeup_is_not_dispatched_on_rollback(factory, monkeypatch):
    install_ai_wakeup_hooks(factory, _configuration())
    calls = []
    monkeypatch.setattr("app.runtime.task_dispatch.dispatch_ai", lambda *args: calls.append(args))
    with pytest.raises(RuntimeError), factory.begin() as session:
        session.add(_job())
        session.flush()
        raise RuntimeError("abort")
    assert not calls


def test_savepoint_commit_does_not_dispatch_before_outer_commit(factory, monkeypatch):
    install_ai_wakeup_hooks(factory, _configuration())
    calls = []
    monkeypatch.setattr("app.runtime.task_dispatch.dispatch_ai", lambda *args: calls.append(args))
    row = _job()
    with factory.begin() as session:
        with session.begin_nested():
            session.add(row)
            session.flush()
        assert not calls
    assert len(calls) == 1 and calls[0][1:] == ("recovery", row.id)


def test_ai_reconciliation_refuses_when_paused():
    with pytest.raises(RuntimeError, match="disabled"):
        reconcile_due_ai(MagicMock(), AICloudTasksSettings(), attempt=1, stale_after_seconds=60)


def test_ai_reconciliation_keeps_unconfirmed_job_and_obeys_limit(monkeypatch, caplog):
    from lumi_service_auth.cloud_tasks import TaskDispatchError

    job_id = uuid4()
    session = MagicMock()
    session.scalars.return_value.all.return_value = [job_id]
    caplog.set_level(logging.WARNING, logger="app.ai")

    def fail(_configuration, kind, row_id, *, attempt):
        assert (kind, row_id, attempt) == ("ingestion", job_id, 9)
        error = TaskDispatchError("unconfirmed")
        error.__cause__ = type("PermissionDenied", (Exception,), {"code": lambda _self: 403})()
        raise error

    monkeypatch.setattr("app.runtime.task_dispatch.dispatch_ai", fail)
    assert reconcile_due_ai(session, _configuration(), attempt=9, stale_after_seconds=60, limit=1) == (0, 1)
    assert "ai_task_dispatch_permission_denied" in caplog.messages
    session.commit.assert_not_called()
    assert session.scalars.call_count == 1
