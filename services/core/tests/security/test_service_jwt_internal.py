import json
import time
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.security import HTTPAuthorizationCredentials
from starlette.requests import Request

from app.common.auth_dependencies import require_service_scopes, verify_internal_service_key
from app.common.config import settings
from app.common.errors import AppError


@pytest.fixture
def service_jwt(tmp_path, monkeypatch):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_path = tmp_path / "learning-private.pem"
    private_path.write_bytes(
        private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    public_pem = (
        private_key.public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )
    trusted = {
        "learning-test": {
            "issuer": "urn:lumi:service:learning",
            "subject": "learning",
            "public_key_pem": public_pem,
            "audiences": ["core"],
            "scopes": [
                "core:auth:introspect",
                "core:check_access",
                "core:calendar:learning-deadlines:write",
                "core:notifications:learning-events:write",
            ],
        }
    }
    monkeypatch.setattr(settings, "service_jwt_trusted_keys_json", json.dumps(trusted))
    monkeypatch.setattr(settings, "internal_service_secret", None)
    return private_key


def _token(private_key, *, audience="core", scope="core:check_access"):
    issued = int(time.time())
    return jwt.encode(
        {
            "iss": "urn:lumi:service:learning",
            "sub": "learning",
            "aud": audience,
            "scope": [scope],
            "token_type": "service",
            "iat": issued,
            "exp": issued + 120,
        },
        private_key,
        algorithm="RS256",
        headers={"kid": "learning-test", "typ": "JWT"},
    )


def _request(path, *, token=None, legacy_key=None):
    headers = []
    if token:
        headers.append((b"authorization", f"Bearer {token}".encode()))
    if legacy_key:
        headers.append((b"x-service-key", legacy_key.encode()))
    return Request({"type": "http", "method": "GET", "path": path, "headers": headers})


def test_core_internal_access_accepts_scoped_service_jwt(service_jwt):
    scopes = verify_internal_service_key(
        _request("/internal/v1/classes/" + str(uuid4()) + "/access", token=_token(service_jwt)),
        HTTPAuthorizationCredentials(scheme="Bearer", credentials=_token(service_jwt)),
    )

    assert "core:check_access" in scopes


def test_core_internal_access_rejects_wrong_audience_and_scope(service_jwt):
    path = "/internal/v1/classes/" + str(uuid4()) + "/access"
    for token in (
        _token(service_jwt, audience="document"),
        _token(service_jwt, scope="core:auth:introspect"),
    ):
        with pytest.raises(AppError) as error:
            verify_internal_service_key(
                _request(path, token=token),
                HTTPAuthorizationCredentials(scheme="Bearer", credentials=token),
            )
        assert error.value.status_code in {401, 403}


def test_configured_service_jwt_trust_does_not_fall_back_to_x_service_key(service_jwt):
    with pytest.raises(AppError) as error:
        verify_internal_service_key(
            _request("/internal/v1/auth/introspect", legacy_key="legacy-secret"), None
        )
    assert error.value.status_code == 401


def test_service_scope_dependency_returns_verified_service_principal(service_jwt):
    credential = HTTPAuthorizationCredentials(scheme="Bearer", credentials=_token(service_jwt))

    principal = require_service_scopes("core:check_access", audience="core")(credential)

    assert principal.service_id == "learning"
    assert principal.audience == "core"
    assert principal.scopes == frozenset({"core:check_access"})


def test_service_scope_dependency_fails_closed_for_wrong_scope(service_jwt):
    credential = HTTPAuthorizationCredentials(
        scheme="Bearer", credentials=_token(service_jwt, scope="core:auth:introspect")
    )

    with pytest.raises(AppError) as error:
        require_service_scopes("core:check_access", audience="core")(credential)

    assert error.value.status_code == 403
