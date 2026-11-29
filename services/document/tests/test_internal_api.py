from datetime import UTC, datetime, timedelta
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from lumi_service_auth import ServicePrincipal

from document_service.contracts.dto import RagScopeDocumentRef, RagScopeValidationRequest
from document_service.internal_api import (
    get_classroom_rag_scope,
    stream_ingestion_file,
    validate_rag_scope,
)


def _caller():
    return ServicePrincipal(
        issuer="urn:lumi:service:ai",
        service_id="ai",
        audience="document",
        scopes=frozenset(
            {"document:file:read", "document:rag_scope:read", "document:rag_scope:validate"}
        ),
        key_id="ai-test-key",
    )


class _Storage:
    def __init__(self, content):
        self.content = content
        self.opened = []

    def open_read(self, key):
        self.opened.append(key)
        return BytesIO(self.content)


def test_internal_file_stream_is_bound_to_active_ingestion_job():
    document_id, version_id, job_id = uuid4(), uuid4(), uuid4()
    version = SimpleNamespace(
        id=version_id,
        document_id=document_id,
        storage_key="v1/document/version",
        size_bytes=4,
        mime_type="text/plain",
        sha256="a" * 64,
        file_status="STORED",
    )
    job = SimpleNamespace(
        id=job_id,
        version_id=version_id,
        status="PROCESSING",
        lease_until=datetime.now(UTC) + timedelta(minutes=1),
    )
    document = SimpleNamespace(id=document_id, status="ACTIVE")

    class Session:
        def get(self, model, identifier, **_kwargs):
            if model.__name__ == "DocumentVersion" and identifier == version_id:
                return version
            if model.__name__ == "IngestionJob" and identifier == job_id:
                return job
            if model.__name__ == "Document" and identifier == document_id:
                return document
            return None

        def rollback(self):
            pass

    storage = _Storage(b"file")
    response = stream_ingestion_file(
        version_id,
        _caller(),
        Session(),
        storage,
        job_id,
    )
    assert response.status_code == 200
    assert response.headers["Content-Length"] == "4"
    assert response.headers["X-Content-SHA256"] == "a" * 64
    assert storage.opened == ["v1/document/version"]


@pytest.mark.parametrize(
    "job_overrides",
    [
        {"version_id": uuid4()},
        {"status": "FAILED"},
        {"status": "PENDING"},
    ],
)
def test_internal_file_rejects_unrelated_or_expired_job(job_overrides):
    document_id, version_id, job_id = uuid4(), uuid4(), uuid4()
    version = SimpleNamespace(
        id=version_id,
        document_id=document_id,
        storage_key="v1/doc/version",
        size_bytes=4,
        mime_type="text/plain",
        sha256="a" * 64,
        file_status="STORED",
    )
    job_fields = {
        "id": job_id,
        "version_id": version_id,
        "status": "PROCESSING",
        "lease_until": datetime.now(UTC) + timedelta(minutes=1),
    }
    job_fields.update(job_overrides)
    job = SimpleNamespace(**job_fields)
    document = SimpleNamespace(id=document_id, status="ACTIVE")

    class Session:
        def get(self, model, _identifier, **_kwargs):
            return {
                "DocumentVersion": version,
                "IngestionJob": job,
                "Document": document,
            }.get(model.__name__)

        def rollback(self):
            pass

    storage = _Storage(b"file")
    with pytest.raises(HTTPException) as error:
        stream_ingestion_file(version_id, _caller(), Session(), storage, job_id)
    assert error.value.status_code == 404
    assert storage.opened == []


def test_rag_scope_exposes_only_repository_verified_references(monkeypatch):
    from document_service import internal_api

    document = SimpleNamespace(id=uuid4())
    version = SimpleNamespace(id=uuid4())
    job = SimpleNamespace(index_ref="index-v1")
    monkeypatch.setattr(
        internal_api.DocumentRepository,
        "rag_scope",
        lambda _self, _classroom_id: [(document, version, job)],
    )
    response = get_classroom_rag_scope(uuid4(), _caller(), object())
    assert response.documents == [
        RagScopeDocumentRef(
            document_id=document.id,
            version_id=version.id,
            index_ref="index-v1",
        )
    ]


def test_rag_scope_validation_returns_only_references_that_became_invalid(monkeypatch):
    from document_service import internal_api

    classroom_id = uuid4()
    valid = RagScopeDocumentRef(document_id=uuid4(), version_id=uuid4(), index_ref="index-v1")
    invalid = RagScopeDocumentRef(document_id=uuid4(), version_id=uuid4(), index_ref="index-v2")
    monkeypatch.setattr(
        internal_api.DocumentRepository,
        "validate_rag_reference",
        lambda _self, _class, _doc, _version, index: index == "index-v1",
    )
    response = validate_rag_scope(
        RagScopeValidationRequest(classroom_id=classroom_id, documents=[valid, invalid]),
        _caller(),
        object(),
    )
    assert response.valid is False
    assert response.invalid_documents == [invalid]
