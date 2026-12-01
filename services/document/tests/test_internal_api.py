from datetime import UTC, datetime, timedelta
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from lumi_service_auth import ServicePrincipal
from sqlalchemy import CheckConstraint, MetaData, create_engine
from sqlalchemy.orm import Session

from document_service.contracts.dto import (
    IndexRebuildRequest,
    RagScopeDocumentRef,
    RagScopeValidationRequest,
)
from document_service.db import Base
from document_service.internal_api import (
    get_ai_index_rebuild_status,
    get_classroom_rag_scope,
    request_ai_index_rebuild,
    stream_ingestion_file,
    validate_rag_scope,
)
from document_service.models import Document, DocumentGrant, DocumentVersion, IngestionJob
from document_service.repository import DocumentConflict, DocumentNotFound, DocumentRepository


def _caller():
    return ServicePrincipal(
        issuer="urn:lumi:service:ai",
        service_id="ai",
        audience="document",
        scopes=frozenset(
            {
                "document:file:read",
                "document:rag_scope:read",
                "document:rag_scope:validate",
                "document:index:rebuild",
                "document:index:rebuild:status",
            }
        ),
        key_id="ai-test-key",
    )


def _sqlite_session():
    engine = create_engine(
        "sqlite://",
        execution_options={"schema_translate_map": {"document": None}},
    )
    metadata = MetaData(schema=Base.metadata.schema)
    for table in Base.metadata.tables.values():
        copied = table.to_metadata(metadata)
        for constraint in list(copied.constraints):
            if isinstance(constraint, CheckConstraint) and "~" in str(constraint.sqltext):
                copied.constraints.discard(constraint)
        for column in copied.columns:
            if column.server_default is not None and "gen_random_uuid()" in str(column.server_default.arg):
                column.server_default = None
        for index in copied.indexes:
            if "postgresql" in index.dialect_options:
                index.dialect_options["sqlite"]["where"] = index.dialect_options["postgresql"].get("where")
    metadata.create_all(engine)
    return engine, Session(engine, expire_on_commit=False)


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


def test_ai_index_rebuild_uses_document_identity_and_stable_idempotency(monkeypatch):
    from document_service import internal_api

    document_id, version_id, recovery_key, job_id = (uuid4() for _ in range(4))
    document = SimpleNamespace(id=document_id, status="ACTIVE", active_rag_version_id=version_id)
    version = SimpleNamespace(id=version_id, document_id=document_id)
    job = SimpleNamespace(
        id=job_id,
        version_id=version_id,
        status="PENDING",
        index_ref=None,
        error_code=None,
    )

    class Repository:
        def request_ai_index_rebuild(self, **kwargs):
            assert kwargs == {
                "document_id": document_id,
                "version_id": version_id,
                "recovery_key": recovery_key,
                "expected_index_ref": "old-index-ref",
            }
            return job, False

        def active_grants(self, _document_id):
            return [object()]

    class Session:
        def get(self, model, key):
            return {"Document": document, "DocumentVersion": version}.get(model.__name__)

        def rollback(self):
            pass

    monkeypatch.setattr(internal_api, "DocumentRepository", lambda _session: Repository())
    body = IndexRebuildRequest(
        recovery_key=recovery_key,
        document_id=document_id,
        expected_index_ref="old-index-ref",
    )
    response = request_ai_index_rebuild(
        version_id,
        body,
        _caller(),
        Session(),
        recovery_key,
    )
    assert response.status == "PENDING"
    assert response.active_version is True
    assert response.authorized is True
    assert response.reused_current is False


def test_ai_index_rebuild_status_is_bound_to_version_recovery_and_current_grant(monkeypatch):
    from document_service import internal_api

    document_id, version_id, recovery_key, job_id = (uuid4() for _ in range(4))
    document = SimpleNamespace(id=document_id, status="ACTIVE", active_rag_version_id=version_id)
    version = SimpleNamespace(id=version_id, document_id=document_id)
    job = SimpleNamespace(
        id=job_id,
        version_id=version_id,
        status="SUCCEEDED",
        index_ref="new-index-ref",
        error_code=None,
    )

    class Repository:
        def get_ai_index_rebuild_job(self, **kwargs):
            assert kwargs == {
                "version_id": version_id,
                "job_id": job_id,
                "recovery_key": recovery_key,
                "expected_index_ref": "old-index-ref",
            }
            return job

        def active_grants(self, _document_id):
            return []

    class Session:
        def get(self, model, key):
            return {"Document": document, "DocumentVersion": version}.get(model.__name__)

        def rollback(self):
            pass

    monkeypatch.setattr(internal_api, "DocumentRepository", lambda _session: Repository())
    response = get_ai_index_rebuild_status(
        version_id,
        job_id,
        _caller(),
        Session(),
        document_id,
        recovery_key,
        "old-index-ref",
    )
    assert response.status == "SUCCEEDED"
    assert response.index_ref == "new-index-ref"
    assert response.authorized is False


def test_document_rebuild_job_is_durable_deduplicated_and_uses_new_terminal_identity():
    engine, session = _sqlite_session()
    document_id, version_id, classroom_id, owner_id = (uuid4() for _ in range(4))
    initial_job_id, recovery_key = uuid4(), uuid4()
    now = datetime.now(UTC)
    document = Document(
        id=document_id,
        owner_id=owner_id,
        title="Course PDF",
        status="ACTIVE",
        latest_version_id=version_id,
        active_rag_version_id=version_id,
    )
    version = DocumentVersion(
        id=version_id,
        document_id=document_id,
        version_number=1,
        storage_key="opaque-storage-key",
        original_filename="course.pdf",
        mime_type="application/pdf",
        size_bytes=12,
        sha256="a" * 64,
        file_status="STORED",
        created_at=now,
        stored_at=now,
    )
    initial = IngestionJob(
        id=initial_job_id,
        version_id=version_id,
        idempotency_key=f"initial:{version_id}",
        status="SUCCEEDED",
        attempt_number=1,
        index_ref="old-index-ref",
        created_at=now - timedelta(minutes=2),
        updated_at=now - timedelta(minutes=1),
        completed_at=now - timedelta(minutes=1),
    )
    session.add_all(
        [
            document,
            version,
            DocumentGrant(
                id=uuid4(),
                document_id=document_id,
                classroom_id=classroom_id,
                granted_by=owner_id,
                granted_at=now,
            ),
            initial,
        ]
    )
    session.commit()
    repository = DocumentRepository(session)

    first, reused = repository.request_ai_index_rebuild(
        document_id=document_id,
        version_id=version_id,
        recovery_key=recovery_key,
        expected_index_ref="old-index-ref",
    )
    replay, replay_reused = repository.request_ai_index_rebuild(
        document_id=document_id,
        version_id=version_id,
        recovery_key=recovery_key,
        expected_index_ref="old-index-ref",
    )
    assert first.id != initial_job_id
    assert first.idempotency_key != initial.idempotency_key
    assert first.idempotency_key.startswith(f"ai-index-rebuild:{recovery_key}:")
    assert replay.id == first.id
    assert reused is False and replay_reused is False
    with pytest.raises(DocumentConflict):
        repository.request_ai_index_rebuild(
            document_id=document_id,
            version_id=version_id,
            recovery_key=recovery_key,
            expected_index_ref="changed-index-ref",
        )

    first.status = "SUCCEEDED"
    first.index_ref = "new-index-ref"
    first.completed_at = now
    session.commit()
    reused_current, reused = repository.request_ai_index_rebuild(
        document_id=document_id,
        version_id=version_id,
        recovery_key=uuid4(),
        expected_index_ref="old-index-ref",
    )
    assert reused is True
    assert reused_current.id == first.id
    next_key = uuid4()
    next_job, next_reused = repository.request_ai_index_rebuild(
        document_id=document_id,
        version_id=version_id,
        recovery_key=next_key,
        expected_index_ref="new-index-ref",
    )
    assert next_job.id != first.id
    assert next_job.idempotency_key != first.idempotency_key
    assert next_reused is False

    document.active_rag_version_id = uuid4()
    session.commit()
    with pytest.raises(DocumentNotFound):
        repository.request_ai_index_rebuild(
            document_id=document_id,
            version_id=version_id,
            recovery_key=uuid4(),
            expected_index_ref="new-index-ref",
        )
    document.active_rag_version_id = version_id
    grant = session.query(DocumentGrant).filter_by(document_id=document_id).one()
    grant.revoked_by = owner_id
    grant.revoked_at = now
    session.commit()
    with pytest.raises(DocumentNotFound):
        repository.request_ai_index_rebuild(
            document_id=document_id,
            version_id=version_id,
            recovery_key=uuid4(),
            expected_index_ref="new-index-ref",
        )
    session.close()
    engine.dispose()
