from __future__ import annotations

import uuid

import pytest

from services.rag.worker.audit import audit_event


def test_audit_rejects_source_content_and_non_allowlisted_metadata():
    with pytest.raises(ValueError, match="non-allowlisted"):
        audit_event(
            action="UPLOAD",
            outcome="ACCEPTED",
            actor_type="INTERNAL_SERVICE",
            details={"source_key": "uploads/private/file.pdf"},
        )
    with pytest.raises(ValueError, match="scalar"):
        audit_event(
            action="UPLOAD",
            outcome="ACCEPTED",
            actor_type="INTERNAL_SERVICE",
            details={"source_prefix": ["raw document text"]},
        )


def test_audit_normalizes_identifiers():
    document_id = uuid.uuid4()
    event = audit_event(
        action="PUBLISH",
        outcome="SUCCEEDED",
        actor_type="WORKER",
        document_id=document_id,
        details={"version_id": uuid.uuid4()},
    )
    assert event.document_id == document_id
    assert uuid.UUID(event.details["version_id"])
