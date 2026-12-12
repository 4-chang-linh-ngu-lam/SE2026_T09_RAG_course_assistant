from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from document_service.auth import require_document_user
from document_service.config import Settings
from document_service.core_authorization import CoreAuthorizationUnavailable
from document_service.core_identity import CoreUserPrincipal
from document_service.db import Database, get_db
from document_service.main import create_app
from document_service.runtime import (
    get_core_authorization_client,
    get_storage_backend,
    get_upload_scanner,
)
from document_service.storage.local import LocalFileStorage
from document_service.upload_security import MalwareDetected, MalwareScannerUnavailable


class _Scanner:
    async def scan(self, stream, *, filename, mime_type):
        assert filename
        assert mime_type

    async def check_ready(self):
        return None


def _app(tmp_path, *, scanner=None):
    app = create_app(
        Database(Settings(_env_file=None)),
        storage_backend=LocalFileStorage(tmp_path),
        upload_scanner=scanner,
    )
    app.dependency_overrides[get_db] = lambda: object()
    app.dependency_overrides[require_document_user] = lambda: CoreUserPrincipal(
        sub=uuid4(), roles=["LECTURER"], school_id=uuid4()
    )
    app.dependency_overrides[get_storage_backend] = lambda: LocalFileStorage(tmp_path)
    if scanner is not None:
        app.dependency_overrides[get_upload_scanner] = lambda: scanner
    return app


def test_upload_stays_closed_when_no_malware_scanner_is_configured(tmp_path):
    app = _app(tmp_path)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/documents",
            data={"title": "Course notes"},
            files={"file": ("notes.pdf", b"%PDF-1.7\n%%EOF", "application/pdf")},
        )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"


def test_readiness_stays_closed_when_database_is_ready_but_scanner_is_missing(monkeypatch):
    from document_service import main

    database = Database(Settings(_env_file=None))
    monkeypatch.setattr(database, "ping", lambda: None)
    monkeypatch.setattr(main, "create_upload_scanner", lambda: None)
    app = create_app(database)

    with TestClient(app) as client:
        response = client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"
    assert "Document malware scanner unavailable" not in response.text


def test_malformed_upload_is_rejected_before_scanner_or_database_work(tmp_path):
    scanner = _Scanner()
    app = _app(tmp_path, scanner=scanner)
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/documents",
            data={"title": "Course notes"},
            files={"file": ("notes.pdf", b"not a pdf", "application/pdf")},
        )
    assert response.status_code == 415
    assert response.json()["error"]["code"] == "HTTP_ERROR"


@pytest.mark.parametrize(
    ("scanner_error", "expected_status"),
    [(MalwareDetected(), 422), (MalwareScannerUnavailable(), 503)],
)
def test_rejected_or_unscannable_upload_never_creates_document_or_file(
    tmp_path, monkeypatch, scanner_error, expected_status
):
    from document_service import public_api

    class RejectingScanner:
        async def scan(self, _stream, *, filename, mime_type):
            raise scanner_error

        async def check_ready(self):
            return None

    def no_document_write(_session):
        pytest.fail("a rejected upload must not begin a document/version/job write")

    monkeypatch.setattr(public_api, "_document_repository", no_document_write)
    app = _app(tmp_path, scanner=RejectingScanner())
    with TestClient(app) as client:
        response = client.post(
            "/api/v1/documents",
            data={"title": "Synthetic scanner regression"},
            files={"file": ("safe.pdf", b"%PDF-1.7\n%%EOF", "application/pdf")},
        )

    assert response.status_code == expected_status
    assert list(tmp_path.iterdir()) == []


def test_public_routes_require_user_authentication_before_reaching_dependencies():
    app = create_app(Database(Settings(_env_file=None)))
    with TestClient(app) as client:
        response = client.get("/api/v1/documents")
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_create_document_grant_accepts_http_uuid_string_and_authorizes_classroom(
    tmp_path, monkeypatch
):
    from datetime import UTC, datetime

    from document_service import public_api
    from document_service.contracts.dto import GrantRead

    document_id, classroom_id = uuid4(), uuid4()
    actor = CoreUserPrincipal(sub=uuid4(), roles=["LECTURER"], school_id=uuid4())
    expected = GrantRead(
        id=uuid4(),
        document_id=document_id,
        classroom_id=classroom_id,
        granted_by=actor.sub,
        granted_at=datetime.now(UTC),
        revoked_at=None,
    )

    class Repository:
        def create_grant(self, **kwargs):
            assert kwargs == {
                "document_id": document_id,
                "owner_id": actor.sub,
                "classroom_id": classroom_id,
                "actor_id": actor.sub,
            }
            return object(), True

        def grant_read(self, _grant):
            return expected

    class Core:
        async def check_class_action(self, **kwargs):
            assert kwargs == {
                "user_id": actor.sub,
                "classroom_id": classroom_id,
                "action": public_api.DocumentAuthorizationAction.DOCUMENT_SHARE,
            }
            return True

    monkeypatch.setattr(public_api, "_document_repository", lambda _session: Repository())
    app = create_app(Database(Settings(_env_file=None)))
    app.dependency_overrides[get_db] = lambda: object()
    app.dependency_overrides[require_document_user] = lambda: actor
    app.dependency_overrides[get_core_authorization_client] = Core

    with TestClient(app) as client:
        response = client.post(
            f"/api/v1/documents/{document_id}/grants",
            json={"classroom_id": str(classroom_id)},
        )

    assert response.status_code == 201
    assert response.json() == expected.model_dump(mode="json")


def test_document_read_fails_closed_for_core_denial_and_dependency_failure(tmp_path, monkeypatch, caplog):
    from document_service import public_api

    document_id = uuid4()
    classroom_id = uuid4()
    actor_id = uuid4()
    actor = CoreUserPrincipal(sub=actor_id, roles=["STUDENT"], school_id=uuid4())

    class Repository:
        def get_document(self, _document_id):
            return SimpleNamespace(id=document_id, owner_id=uuid4(), status="ACTIVE")

        def active_grants(self, _document_id):
            return [SimpleNamespace(classroom_id=classroom_id)]

    class Session:
        def rollback(self):
            pass

    class Core:
        def __init__(self, error=None):
            self.error = error
            self.calls = 0

        async def check_class_action(self, **_kwargs):
            self.calls += 1
            if self.error:
                raise self.error
            return False

    monkeypatch.setattr(public_api, "_document_repository", lambda _session: Repository())
    app = create_app(Database(Settings(_env_file=None)))
    app.dependency_overrides[get_db] = lambda: Session()
    app.dependency_overrides[require_document_user] = lambda: actor
    core = Core()
    app.dependency_overrides[get_core_authorization_client] = lambda: core

    with TestClient(app) as client:
        first = client.get(f"/api/v1/documents/{document_id}")
        second = client.get(f"/api/v1/documents/{document_id}")
    assert first.status_code == 404
    assert second.status_code == 404
    assert core.calls == 2

    failing_app = create_app(Database(Settings(_env_file=None)))
    failing_app.dependency_overrides[get_db] = lambda: Session()
    failing_app.dependency_overrides[require_document_user] = lambda: actor
    failing_app.dependency_overrides[get_core_authorization_client] = lambda: Core(
        CoreAuthorizationUnavailable("Core timeout")
    )
    with TestClient(failing_app) as client:
        failure = client.get(f"/api/v1/documents/{document_id}")
    assert failure.status_code == 503
    assert "Core timeout" not in failure.text
    assert "CoreAuthorizationUnavailable" in caplog.text
    assert "Core timeout" not in caplog.text


def test_class_preview_is_bound_to_active_class_grant_and_exact_pdf_version(
    tmp_path, monkeypatch
):
    from document_service import public_api

    document_id, classroom_id, version_id = uuid4(), uuid4(), uuid4()
    actor = CoreUserPrincipal(sub=uuid4(), roles=["STUDENT"], school_id=uuid4())
    document = SimpleNamespace(
        id=document_id,
        owner_id=uuid4(),
        status="ACTIVE",
        active_rag_version_id=version_id,
    )
    version = SimpleNamespace(
        id=version_id,
        document_id=document_id,
        file_status="STORED",
        storage_key="storage-secret-never-returned",
        size_bytes=12,
        sha256="a" * 64,
        mime_type="application/pdf",
        original_filename="Tài liệu.pdf",
    )
    grant = SimpleNamespace(classroom_id=classroom_id)

    class Repository:
        grant_reads = 0

        def get_document(self, _document_id):
            return document

        def active_class_grant(self, _document_id, _classroom_id):
            self.grant_reads += 1
            return grant

        def get_version(self, _document_id, _version_id):
            return version

    class Session:
        def rollback(self):
            pass

    class Core:
        async def check_class_action(self, **kwargs):
            assert kwargs == {
                "user_id": actor.sub,
                "classroom_id": classroom_id,
                "action": public_api.DocumentAuthorizationAction.DOCUMENT_READ,
            }
            return True

    class Storage:
        def __init__(self):
            self.opened = []

        def open_read(self, storage_key):
            self.opened.append(storage_key)
            return BytesIO(b"%PDF-1.7\nEOF")

    repository, storage = Repository(), Storage()
    monkeypatch.setattr(public_api, "_document_repository", lambda _session: repository)
    app = create_app(Database(Settings(_env_file=None)))
    app.dependency_overrides[get_db] = lambda: Session()
    app.dependency_overrides[require_document_user] = lambda: actor
    app.dependency_overrides[get_core_authorization_client] = lambda: Core()
    app.dependency_overrides[get_storage_backend] = lambda: storage

    with TestClient(app) as client:
        response = client.get(
            f"/api/v1/classrooms/{classroom_id}/documents/{document_id}/versions/{version_id}/preview"
        )

    assert response.status_code == 200
    assert response.content == b"%PDF-1.7\nEOF"
    assert response.headers["X-Document-ID"] == str(document_id)
    assert response.headers["X-Document-Version-ID"] == str(version_id)
    assert response.headers["Cache-Control"] == "no-store"
    assert "inline" in response.headers["Content-Disposition"]
    assert "storage-secret" not in response.text
    assert repository.grant_reads == 2
    assert storage.opened == [version.storage_key]


def test_class_preview_denies_wrong_class_and_revocation_before_opening_storage(
    tmp_path, monkeypatch
):
    from document_service import public_api

    document_id, classroom_id, version_id = uuid4(), uuid4(), uuid4()
    actor = CoreUserPrincipal(sub=uuid4(), roles=["STUDENT"], school_id=uuid4())
    document = SimpleNamespace(
        id=document_id,
        owner_id=uuid4(),
        status="ACTIVE",
        active_rag_version_id=version_id,
    )
    version = SimpleNamespace(
        id=version_id,
        document_id=document_id,
        file_status="STORED",
        storage_key="storage-secret",
        size_bytes=12,
        sha256="a" * 64,
        mime_type="application/pdf",
        original_filename="file.pdf",
    )

    class Repository:
        grant_reads = 0

        def get_document(self, _document_id):
            return document

        def active_class_grant(self, _document_id, requested_classroom_id):
            if requested_classroom_id != classroom_id:
                return None
            self.grant_reads += 1
            return SimpleNamespace(classroom_id=classroom_id) if self.grant_reads == 1 else None

        def get_version(self, _document_id, _version_id):
            return version

    class Session:
        def rollback(self):
            pass

    class Core:
        allowed = False

        async def check_class_action(self, **_kwargs):
            return self.allowed

    class Storage:
        opened = False

        def open_read(self, _storage_key):
            self.opened = True
            return BytesIO(b"private PDF bytes")

    repository, storage, core = Repository(), Storage(), Core()
    monkeypatch.setattr(public_api, "_document_repository", lambda _session: repository)
    app = create_app(Database(Settings(_env_file=None)))
    app.dependency_overrides[get_db] = lambda: Session()
    app.dependency_overrides[require_document_user] = lambda: actor
    app.dependency_overrides[get_core_authorization_client] = lambda: core
    app.dependency_overrides[get_storage_backend] = lambda: storage
    other_classroom_id = uuid4()

    with TestClient(app) as client:
        wrong_class = client.get(
            f"/api/v1/classrooms/{other_classroom_id}/documents/{document_id}/versions/{version_id}/preview"
        )
        denied = client.get(
            f"/api/v1/classrooms/{classroom_id}/documents/{document_id}/versions/{version_id}/preview"
        )
        core.allowed = True
        repository.grant_reads = 0
        revoked = client.get(
            f"/api/v1/classrooms/{classroom_id}/documents/{document_id}/versions/{version_id}/preview"
        )

    assert wrong_class.status_code == 404
    assert denied.status_code == 404
    assert revoked.status_code == 404
    assert b"private PDF bytes" not in wrong_class.content + denied.content + revoked.content
    assert repository.grant_reads == 2
    assert storage.opened is False
