from types import SimpleNamespace
from uuid import uuid4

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


class _Scanner:
    async def scan(self, stream, *, filename, mime_type):
        assert filename
        assert mime_type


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


def test_public_routes_require_user_authentication_before_reaching_dependencies():
    app = create_app(Database(Settings(_env_file=None)))
    with TestClient(app) as client:
        response = client.get("/api/v1/documents")
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_document_read_fails_closed_for_core_denial_and_dependency_failure(tmp_path, monkeypatch):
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
