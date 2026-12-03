from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from document_service.config import settings
from document_service.db import transaction
from document_service.models import IngestionJob
from document_service.task_dispatch import reconcile_due_documents


def test_worker_wakeup_is_after_commit_and_tracks_early_flush(monkeypatch):
    monkeypatch.setattr(settings, "cloud_tasks_dispatch_enabled", True)
    session = Session()
    row = IngestionJob(id=uuid4(), version_id=uuid4(), idempotency_key="test")
    session.add(row)
    committed = []
    monkeypatch.setattr(session, "commit", lambda: committed.append(True))
    calls = []
    monkeypatch.setattr(
        "document_service.task_dispatch.dispatch_document",
        lambda row_id: calls.append((row_id, bool(committed))),
    )
    with transaction(session):
        session.dispatch.after_flush(session, None)
        assert not calls
    assert calls == [(row.id, True)]
    session.close()


def test_reconciliation_excludes_permanent_conflict_hold(monkeypatch):
    monkeypatch.setattr(settings, "cloud_tasks_dispatch_enabled", True)
    session = MagicMock()
    session.scalars.return_value.all.return_value = []
    assert reconcile_due_documents(session, attempt=1) == (0, 0)
    statement = session.scalars.call_args.args[0]
    sql = str(statement.compile(dialect=postgresql.dialect()))
    assert "IS DISTINCT FROM" in sql
    assert "error_code" in sql


def test_reconciliation_refuses_when_paused(monkeypatch):
    monkeypatch.setattr(settings, "cloud_tasks_dispatch_enabled", False)
    with pytest.raises(RuntimeError, match="disabled"):
        reconcile_due_documents(MagicMock(), attempt=1)
