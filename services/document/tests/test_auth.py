import base64
import json
import time
from pathlib import Path
from typing import Annotated

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from lumi_service_auth import ServiceAuthConfig, issue_service_jwt

from document_service.auth import (
    DOCUMENT_AI_CALLER,
    DOCUMENT_AI_OPERATION_SCOPES,
    DOCUMENT_SERVICE_AUDIENCE,
    DocumentAiScope,
    require_document_ai_scope,
    require_service_jwt,
)
from document_service.config import Settings
from document_service.errors import register_error_handlers

_AI_SCOPE = "document:file:read"
_AI_OTHER_SCOPE = "document:rag_scope:read"
_AI_ISSUER = "urn:lumi:test:ai"
_AI_KEY_ID = "test-ai-key"


def _key_pair(tmp_path: Path):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_path = tmp_path / "service-private.pem"
    public_path = tmp_path / "service-public.pem"
    private_path.write_bytes(
        private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    public_path.write_bytes(
        private_key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    return private_key, private_path, public_path


def _fixture(tmp_path: Path):
    private_key, private_path, public_path = _key_pair(tmp_path)
    trust = {
        _AI_KEY_ID: {
            "issuer": _AI_ISSUER,
            "subject": "ai",
            "public_key_file": str(public_path),
            "audiences": ["document"],
            "scopes": [
                _AI_SCOPE,
                _AI_OTHER_SCOPE,
                "document:rag_scope:validate",
                "document:index:rebuild",
                "document:index:rebuild:status",
            ],
        },
        "test-notification-key": {
            "issuer": "urn:lumi:test:notification",
            "subject": "notification",
            "public_key_file": str(public_path),
            "audiences": ["document"],
            "scopes": [
                _AI_SCOPE,
                _AI_OTHER_SCOPE,
                "document:rag_scope:validate",
                "document:index:rebuild",
                "document:index:rebuild:status",
            ],
        },
    }
    settings = Settings(
        service_jwt_identity="document",
        service_jwt_expected_audience="document",
        service_jwt_trusted_keys_json=json.dumps(trust),
        _env_file=None,
    )
    return private_key, private_path, settings


def _token(
    private_path,
    *,
    subject="ai",
    issuer=_AI_ISSUER,
    kid=_AI_KEY_ID,
    scope=_AI_SCOPE,
    audience="document",
    now=None,
):
    config = ServiceAuthConfig(
        service_identity=subject,
        issuer=issuer,
        key_id=kid,
        private_key_file=str(private_path),
        trusted_keys_json="{}",
        expected_audience=audience,
        issued_audiences=tuple(dict.fromkeys((audience, "core"))),
        issued_scopes=(
            _AI_SCOPE,
            _AI_OTHER_SCOPE,
            "document:rag_scope:validate",
            "document:index:rebuild",
            "document:index:rebuild:status",
        ),
        ttl_seconds=300,
        clock_skew_seconds=30,
    )
    return issue_service_jwt(config, audience=audience, scopes={scope}, now=now)


def _app(settings, *, allowed_callers=("ai",), scope=_AI_SCOPE, dependency=None):
    app = FastAPI()
    register_error_handlers(app)
    dependency = dependency or require_service_jwt(
        required_scopes={scope}, allowed_callers=set(allowed_callers), configuration=settings
    )

    @app.get("/test-only/internal-probe")
    def probe(principal: Annotated[object, Depends(dependency)]):
        return {"caller": principal.service_id}

    return app


def _claims_token(private_key, *, token_type="user"):
    def encode(value):
        return base64.urlsafe_b64encode(value).rstrip(b"=")

    now = int(time.time())
    header = encode(json.dumps({"alg": "RS256", "typ": "JWT", "kid": _AI_KEY_ID}).encode())
    payload = encode(
        json.dumps(
            {
                "iss": _AI_ISSUER,
                "sub": "ai",
                "aud": "document",
                "scope": [_AI_SCOPE],
                "token_type": token_type,
                "iat": now,
                "exp": now + 120,
            }
        ).encode()
    )
    message = header + b"." + payload
    signature = private_key.sign(message, padding.PKCS1v15(), hashes.SHA256())
    return b".".join((message, encode(signature))).decode()


def test_valid_service_jwt_uses_shared_verifier_and_caller_allowlist(tmp_path):
    _private_key, private_path, settings = _fixture(tmp_path)
    dependency = require_document_ai_scope(DocumentAiScope.FILE_READ, configuration=settings)
    client = TestClient(_app(settings, dependency=dependency))

    response = client.get(
        "/test-only/internal-probe",
        headers={"Authorization": f"Bearer {_token(private_path)}"},
    )

    assert response.status_code == 200
    assert response.json() == {"caller": "ai"}


def test_invalid_token_type_is_rejected_even_with_a_valid_signature(tmp_path):
    private_key, _private_path, settings = _fixture(tmp_path)
    client = TestClient(_app(settings))

    response = client.get(
        "/test-only/internal-probe",
        headers={"Authorization": f"Bearer {_claims_token(private_key, token_type='user')}"},
    )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "UNAUTHENTICATED"


def test_hmac_user_jwt_and_legacy_service_key_are_not_fallbacks(tmp_path):
    _private_key, _private_path, settings = _fixture(tmp_path)
    encoded_header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').rstrip(b"=")
    hmac_token = b".".join((encoded_header, b"e30", b"signature")).decode()
    client = TestClient(_app(settings))

    user_response = client.get(
        "/test-only/internal-probe", headers={"Authorization": f"Bearer {hmac_token}"}
    )
    legacy_response = client.get(
        "/test-only/internal-probe", headers={"X-Service-Key": "synthetic-legacy-key"}
    )

    assert user_response.status_code == 401
    assert legacy_response.status_code == 401
    assert user_response.headers["WWW-Authenticate"] == "Bearer"
    assert legacy_response.headers["WWW-Authenticate"] == "Bearer"


def test_expired_wrong_issuer_audience_scope_and_unknown_kid_fail_closed(tmp_path):
    _private_key, private_path, settings = _fixture(tmp_path)
    client = TestClient(_app(settings))
    now = int(time.time())
    invalid_tokens = (
        _token(private_path, now=now - 600),
        _token(private_path, issuer="urn:lumi:test:wrong-issuer"),
        _token(private_path, audience="core"),
        _token(private_path, scope=_AI_OTHER_SCOPE),
        _token(private_path, kid="unknown-test-key"),
    )

    for token in invalid_tokens:
        response = client.get(
            "/test-only/internal-probe", headers={"Authorization": f"Bearer {token}"}
        )
        assert response.status_code in {401, 403}
        assert "Bearer " not in response.text


def test_authenticated_but_unapproved_service_caller_is_forbidden(tmp_path):
    _private_key, private_path, settings = _fixture(tmp_path)
    token = _token(
        private_path,
        subject="notification",
        issuer="urn:lumi:test:notification",
        kid="test-notification-key",
    )
    client = TestClient(_app(settings))

    response = client.get("/test-only/internal-probe", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 403


def test_learning_service_can_read_and_validate_rag_scope_but_cannot_fetch_files(tmp_path):
    _private_key, private_path, settings = _fixture(tmp_path)
    trusted = json.loads(settings.service_jwt_trusted_keys_json)
    trusted["test-learning-key"] = {
        "issuer": "urn:lumi:test:learning",
        "subject": "learning",
        "public_key_file": trusted[_AI_KEY_ID]["public_key_file"],
        "audiences": [DOCUMENT_SERVICE_AUDIENCE],
        "scopes": [_AI_SCOPE, _AI_OTHER_SCOPE, "document:rag_scope:validate"],
    }
    settings = settings.model_copy(update={"service_jwt_trusted_keys_json": json.dumps(trusted)})
    learning_read_token = _token(
        private_path,
        subject="learning",
        issuer="urn:lumi:test:learning",
        kid="test-learning-key",
        scope=_AI_OTHER_SCOPE,
    )
    read_client = TestClient(
        _app(
            settings,
            dependency=require_document_ai_scope(
                DocumentAiScope.RAG_SCOPE_READ, configuration=settings
            ),
        )
    )
    assert read_client.get(
        "/test-only/internal-probe",
        headers={"Authorization": f"Bearer {learning_read_token}"},
    ).status_code == 200

    validation_token = _token(
        private_path,
        subject="learning",
        issuer="urn:lumi:test:learning",
        kid="test-learning-key",
        scope="document:rag_scope:validate",
    )
    validation_client = TestClient(
        _app(
            settings,
            dependency=require_document_ai_scope(
                DocumentAiScope.RAG_SCOPE_VALIDATE, configuration=settings
            ),
        )
    )
    assert validation_client.get(
        "/test-only/internal-probe",
        headers={"Authorization": f"Bearer {validation_token}"},
    ).status_code == 200

    file_client = TestClient(
        _app(
            settings,
            dependency=require_document_ai_scope(DocumentAiScope.FILE_READ, configuration=settings),
        )
    )
    file_token = _token(
        private_path,
        subject="learning",
        issuer="urn:lumi:test:learning",
        kid="test-learning-key",
        scope=_AI_SCOPE,
    )
    assert file_client.get(
        "/test-only/internal-probe",
        headers={"Authorization": f"Bearer {file_token}"},
    ).status_code == 403


def test_missing_auth_configuration_returns_503(tmp_path):
    _private_key, private_path, settings = _fixture(tmp_path)
    unconfigured = settings.model_copy(update={"service_jwt_trusted_keys_json": None})
    client = TestClient(_app(unconfigured))
    token = _token(private_path)

    response = client.get("/test-only/internal-probe", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "SERVICE_UNAVAILABLE"


def test_inbound_service_jwt_requires_registered_document_audience(tmp_path):
    _private_key, private_path, settings = _fixture(tmp_path)
    wrong_audience = settings.model_copy(update={"service_jwt_expected_audience": "core"})
    client = TestClient(_app(wrong_audience))

    response = client.get(
        "/test-only/internal-probe",
        headers={"Authorization": f"Bearer {_token(private_path)}"},
    )

    assert response.status_code == 503


def test_ai_scope_registry_is_exact_and_uses_document_audience():
    assert DOCUMENT_SERVICE_AUDIENCE == "document"
    assert DOCUMENT_AI_CALLER == "ai"
    assert {path: scope.value for path, scope in DOCUMENT_AI_OPERATION_SCOPES.items()} == {
        "GET /internal/v1/versions/{version_id}/file": "document:file:read",
        "GET /internal/v1/classrooms/{classroom_id}/rag-scope": "document:rag_scope:read",
        "POST /internal/v1/rag-scope/validate": "document:rag_scope:validate",
        "POST /internal/v1/versions/{version_id}/index-rebuilds": "document:index:rebuild",
        "GET /internal/v1/versions/{version_id}/index-rebuilds/{job_id}": "document:index:rebuild:status",
    }


def test_index_rebuild_scopes_are_ai_only_and_independent(tmp_path):
    _private_key, private_path, settings = _fixture(tmp_path)
    rebuild = _app(
        settings,
        dependency=require_document_ai_scope(
            DocumentAiScope.INDEX_REBUILD, configuration=settings
        ),
    )
    status = _app(
        settings,
        dependency=require_document_ai_scope(
            DocumentAiScope.INDEX_REBUILD_STATUS, configuration=settings
        ),
    )
    with TestClient(rebuild) as client:
        accepted = client.get(
            "/test-only/internal-probe",
            headers={
                "Authorization": f"Bearer {_token(private_path, scope='document:index:rebuild')}"
            },
        )
        wrong_scope = client.get(
            "/test-only/internal-probe",
            headers={
                "Authorization": f"Bearer {_token(private_path, scope='document:index:rebuild:status')}"
            },
        )
        wrong_caller = client.get(
            "/test-only/internal-probe",
            headers={
                "Authorization": f"Bearer {_token(private_path, subject='notification', issuer='urn:lumi:test:notification', kid='test-notification-key', scope='document:index:rebuild')}"
            },
        )
    with TestClient(status) as client:
        status_allowed = client.get(
            "/test-only/internal-probe",
            headers={
                "Authorization": f"Bearer {_token(private_path, scope='document:index:rebuild:status')}"
            },
        )

    assert accepted.status_code == 200
    assert wrong_scope.status_code == 403
    assert wrong_caller.status_code == 403
    assert status_allowed.status_code == 200


def test_dependency_factory_rejects_empty_scope_or_caller_allowlist(tmp_path):
    _private_key, _private_path, settings = _fixture(tmp_path)

    try:
        require_service_jwt(required_scopes=(), allowed_callers={"ai"}, configuration=settings)
    except ValueError as error:
        assert "scope" in str(error)
    else:
        raise AssertionError("An internal dependency must require an explicit scope")

    try:
        require_service_jwt(required_scopes={_AI_SCOPE}, allowed_callers=(), configuration=settings)
    except ValueError as error:
        assert "caller" in str(error)
    else:
        raise AssertionError("An internal dependency must require an explicit caller allowlist")

    try:
        require_service_jwt(
            required_scopes=_AI_SCOPE,
            allowed_callers={"ai"},
            configuration=settings,
        )
    except TypeError as error:
        assert "collections" in str(error)
    else:
        raise AssertionError("A scope string must not be split into character scopes")
