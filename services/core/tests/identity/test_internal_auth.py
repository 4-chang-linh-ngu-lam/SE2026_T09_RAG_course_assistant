from time import time
from types import SimpleNamespace
from uuid import uuid4

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.exc import SQLAlchemyError

from app.common.config import settings
from app.common.db import get_db
from app.common.errors import AppError, register_error_handlers
from app.common.security import create_access_token
from app.common.service_jwt import ServicePrincipal
from app.modules.identity.internal_auth import (
    INTROSPECTION_SCOPE,
    authorize_introspection_caller,
    require_introspection_service,
    router,
)


def _principal(service_id: str = "document", scopes: frozenset[str] | None = None):
    return ServicePrincipal(
        issuer=f"https://{service_id}.internal",
        service_id=service_id,
        audience="core",
        scopes=scopes if scopes is not None else frozenset({INTROSPECTION_SCOPE}),
        key_id=f"{service_id}-key",
    )


def _app(session):
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[require_introspection_service] = lambda: _principal()
    return TestClient(app)


def _session(user_id, status="ACTIVE", session_version=3, *, active_family=True):
    session = SimpleNamespace()
    session.execute = lambda _query: SimpleNamespace(
        all=lambda: [
            SimpleNamespace(
                id=user_id,
                status=status,
                session_version=session_version,
                school_id=uuid4(),
                role=SimpleNamespace(value="LECTURER"),
            )
        ]
    )
    session.scalar = lambda _query: uuid4() if active_family else None
    return session


_TEST_USER_KEY = "test-user-signing-key-that-is-long-enough"


def test_introspection_returns_current_identity_and_roles(monkeypatch):
    monkeypatch.setattr(settings, "secret_key", SecretStr(_TEST_USER_KEY))
    user_id = uuid4()
    session_family_id = uuid4()
    token = create_access_token(user_id, ["LECTURER"], 3, session_family_id=session_family_id)

    with _app(_session(user_id)) as client:
        response = client.post("/internal/v1/auth/introspect", json={"access_token": token})

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {
        "active": True,
        "sub": str(user_id),
        "roles": ["LECTURER"],
        "school_id": response.json()["school_id"],
    }


def test_invalid_user_token_is_an_inactive_result_without_database_lookup(monkeypatch):
    monkeypatch.setattr(settings, "secret_key", SecretStr(_TEST_USER_KEY))
    token = "not-a-jwt"
    session = SimpleNamespace()
    session.execute = lambda _query: pytest.fail("invalid token must not query Identity")

    with _app(session) as client:
        response = client.post("/internal/v1/auth/introspect", json={"access_token": token})

    assert response.status_code == 200
    assert response.json() == {"active": False}
    assert token not in response.text


def test_expired_user_token_is_inactive(monkeypatch):
    monkeypatch.setattr(settings, "secret_key", SecretStr(_TEST_USER_KEY))
    user_id = uuid4()
    now = int(time())
    token = jwt.encode(
        {
            "sub": str(user_id),
            "roles": ["LECTURER"],
            "session_version": 3,
            "session_family_id": str(uuid4()),
            "iat": now - 60,
            "exp": now - 1,
        },
        _TEST_USER_KEY,
        algorithm="HS256",
    )

    with _app(SimpleNamespace()) as client:
        response = client.post("/internal/v1/auth/introspect", json={"access_token": token})

    assert response.status_code == 200
    assert response.json() == {"active": False}


@pytest.mark.parametrize(
    ("claim", "value"),
    [("exp", []), ("iat", float("inf")), ("nbf", {})],
)
def test_malformed_signed_temporal_claims_are_inactive_not_server_errors(monkeypatch, claim, value):
    monkeypatch.setattr(settings, "secret_key", SecretStr(_TEST_USER_KEY))
    user_id = uuid4()
    now = int(time())
    claims = {
        "sub": str(user_id),
        "roles": ["LECTURER"],
        "session_version": 3,
        "session_family_id": str(uuid4()),
        "iat": now,
        "exp": now + 60,
    }
    claims[claim] = value
    token = jwt.encode(claims, _TEST_USER_KEY, algorithm="HS256")
    session = SimpleNamespace()
    session.execute = lambda _query: pytest.fail("malformed token must not query Identity")

    with _app(session) as client:
        response = client.post("/internal/v1/auth/introspect", json={"access_token": token})

    assert response.status_code == 200
    assert response.json() == {"active": False}


@pytest.mark.parametrize(
    ("status", "session_version", "active_family"),
    [("SUSPENDED", 3, True), ("ACTIVE", 2, True), ("ACTIVE", 3, False)],
)
def test_inactive_account_revoked_version_or_revoked_session_is_inactive(
    monkeypatch, status, session_version, active_family
):
    monkeypatch.setattr(settings, "secret_key", SecretStr(_TEST_USER_KEY))
    user_id = uuid4()
    token = create_access_token(user_id, ["LECTURER"], 3, session_family_id=uuid4())

    with _app(_session(user_id, status, session_version, active_family=active_family)) as client:
        response = client.post("/internal/v1/auth/introspect", json={"access_token": token})

    assert response.status_code == 200
    assert response.json() == {"active": False}


def test_legacy_access_token_without_session_binding_fails_closed(monkeypatch):
    monkeypatch.setattr(settings, "secret_key", SecretStr(_TEST_USER_KEY))
    user_id = uuid4()
    token = create_access_token(user_id, ["LECTURER"], 3)
    session = SimpleNamespace()
    session.execute = lambda _query: pytest.fail("unbound token must not query Identity")

    with _app(session) as client:
        response = client.post("/internal/v1/auth/introspect", json={"access_token": token})

    assert response.status_code == 200
    assert response.json() == {"active": False}


def test_identity_database_failure_is_service_unavailable(monkeypatch):
    monkeypatch.setattr(settings, "secret_key", SecretStr(_TEST_USER_KEY))
    user_id = uuid4()
    token = create_access_token(user_id, ["LECTURER"], 3, session_family_id=uuid4())
    session = SimpleNamespace()
    session.execute = lambda _query: (_ for _ in ()).throw(SQLAlchemyError("database offline"))

    with _app(session) as client:
        response = client.post("/internal/v1/auth/introspect", json={"access_token": token})

    assert response.status_code == 503
    assert "database offline" not in response.text


@pytest.mark.parametrize(
    "principal",
    [
        _principal("unknown-service"),
        _principal("document", frozenset({"core:other"})),
    ],
)
def test_unapproved_service_caller_or_scope_is_forbidden(principal):
    with pytest.raises(AppError) as error:
        authorize_introspection_caller(principal)
    assert error.value.status_code == 403


def test_introspection_rejects_user_jwt_or_legacy_service_key_as_caller_auth():
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    with TestClient(app) as client:
        response = client.post(
            "/internal/v1/auth/introspect",
            headers={"X-Service-Key": "legacy-secret"},
            json={"access_token": "user-token"},
        )
    assert response.status_code == 401
