import asyncio
import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from lumi_service_auth import verify_service_jwt

from document_service.config import Settings
from document_service.core_identity import (
    CORE_IDENTITY_AUDIENCE,
    CORE_IDENTITY_SCOPE,
    CoreIdentityClient,
    CoreIdentityConfigurationError,
    CoreIdentityProtocolError,
    CoreIdentityUnavailable,
)
from document_service.service_auth import service_auth_config


def _client_settings(tmp_path: Path, *, timeout=0.75):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_path = tmp_path / "document-private.pem"
    public_path = tmp_path / "document-public.pem"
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
    issuer = "urn:lumi:test:document"
    key_id = "test-document-key"
    trust = {
        key_id: {
            "issuer": issuer,
            "subject": "document",
            "public_key_file": str(public_path),
            "audiences": ["core"],
            "scopes": [CORE_IDENTITY_SCOPE],
        }
    }
    configuration = Settings(
        service_jwt_identity="document",
        service_jwt_issuer=issuer,
        service_jwt_key_id=key_id,
        service_jwt_private_key_file=private_path,
        service_jwt_trusted_keys_json=json.dumps(trust),
        service_jwt_expected_audience="document",
        service_jwt_issued_audiences=["core"],
        service_jwt_issued_scopes=[CORE_IDENTITY_SCOPE],
        core_api_url="http://core:8000",
        core_authorization_timeout_seconds=timeout,
        _env_file=None,
    )
    return configuration, public_path, issuer, key_id


def test_client_uses_exact_service_contract_and_sends_user_token_only_in_body(tmp_path):
    configuration, public_path, issuer, key_id = _client_settings(tmp_path)
    correlation_id = uuid4()
    user_id = uuid4()
    access_token = "user-access-token-secret"
    observed = []

    async def upstream(request):
        observed.append(request)
        token = request.headers["Authorization"].removeprefix("Bearer ")
        principal = verify_service_jwt(
            token,
            service_auth_config(configuration),
            required_scopes={CORE_IDENTITY_SCOPE},
            audience=CORE_IDENTITY_AUDIENCE,
        )
        assert principal.service_id == "document"
        assert principal.scopes == {CORE_IDENTITY_SCOPE}
        assert request.method == "POST"
        assert request.url == "http://core:8000/internal/v1/auth/introspect"
        assert json.loads(request.content) == {"access_token": access_token}
        assert access_token not in request.url.query.decode()
        return httpx.Response(
            200,
            json={"active": True, "sub": str(user_id), "roles": ["LECTURER"]},
            headers={"X-Correlation-ID": str(correlation_id)},
        )

    client = CoreIdentityClient(configuration, transport=httpx.MockTransport(upstream))
    principal = asyncio.run(client.introspect(access_token, correlation_id=correlation_id))

    assert principal is not None
    assert principal.sub == user_id
    assert principal.roles == ["LECTURER"]
    request = observed[0]
    assert request.headers["X-Correlation-ID"] == str(correlation_id)
    assert request.headers["X-Request-ID"] == str(correlation_id)
    assert all(value is not None and value > 0 for value in request.extensions["timeout"].values())
    assert access_token not in request.headers["Authorization"]
    assert issuer and key_id and public_path.exists()


def test_inactive_user_token_is_a_normal_none_result(tmp_path):
    configuration, _public_path, _issuer, _key_id = _client_settings(tmp_path)
    correlation_id = uuid4()

    async def upstream(_request):
        return httpx.Response(
            200,
            json={"active": False},
            headers={"X-Correlation-ID": str(correlation_id)},
        )

    client = CoreIdentityClient(configuration, transport=httpx.MockTransport(upstream))
    assert (
        asyncio.run(client.introspect("expired-user-token", correlation_id=correlation_id)) is None
    )


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={"active": True, "sub": str(uuid4())}),
        httpx.Response(
            200,
            json={"active": True, "sub": str(uuid4()), "roles": ["LECTURER"], "email": "leak"},
        ),
    ],
)
def test_malformed_or_uncorrelated_success_response_fails_closed(tmp_path, response):
    configuration, _public_path, _issuer, _key_id = _client_settings(tmp_path)
    client = CoreIdentityClient(
        configuration,
        transport=httpx.MockTransport(lambda _request: response),
    )
    with pytest.raises(CoreIdentityProtocolError):
        asyncio.run(client.introspect("user-token", correlation_id=uuid4()))


@pytest.mark.parametrize("status", [401, 403])
def test_core_service_auth_rejection_is_configuration_error(tmp_path, status):
    configuration, _public_path, _issuer, _key_id = _client_settings(tmp_path)
    client = CoreIdentityClient(
        configuration,
        transport=httpx.MockTransport(lambda _request: httpx.Response(status)),
    )
    with pytest.raises(CoreIdentityConfigurationError):
        asyncio.run(client.introspect("user-token"))


def test_core_dependency_failure_is_unavailable_and_not_retried(tmp_path):
    configuration, _public_path, _issuer, _key_id = _client_settings(tmp_path)
    attempts = 0

    async def upstream(_request):
        nonlocal attempts
        attempts += 1
        return httpx.Response(503)

    client = CoreIdentityClient(configuration, transport=httpx.MockTransport(upstream))
    with pytest.raises(CoreIdentityUnavailable):
        asyncio.run(client.introspect("user-token"))
    assert attempts == 1


def test_core_identity_timeout_is_required_and_service_identity_is_fixed(tmp_path):
    configuration, _public_path, _issuer, _key_id = _client_settings(tmp_path, timeout=None)
    client = CoreIdentityClient(configuration, transport=httpx.MockTransport(lambda _: None))
    with pytest.raises(CoreIdentityConfigurationError):
        asyncio.run(client.introspect("user-token"))

    wrong_identity = configuration.model_copy(update={"service_jwt_identity": "learning"})
    client = CoreIdentityClient(wrong_identity, transport=httpx.MockTransport(lambda _: None))
    with pytest.raises(CoreIdentityConfigurationError):
        asyncio.run(client.introspect("user-token"))
