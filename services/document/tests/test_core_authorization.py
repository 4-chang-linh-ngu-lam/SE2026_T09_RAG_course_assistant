import ast
import asyncio
import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from lumi_service_auth import ServiceAuthConfig, verify_service_jwt

from document_service import auth as document_auth
from document_service import core_authorization as core_authorization_module
from document_service.config import Settings
from document_service.contracts.dto import DocumentAuthorizationAction
from document_service.core_authorization import (
    CORE_AUTHORIZATION_AUDIENCE,
    CORE_AUTHORIZATION_SCOPE,
    CoreAuthorizationClient,
    CoreAuthorizationConfigurationError,
    CoreAuthorizationProtocolError,
    CoreAuthorizationUnavailable,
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
            "scopes": ["core:check_access"],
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
        service_jwt_issued_scopes=["core:check_access"],
        core_api_url="http://core:8000",
        core_authorization_timeout_seconds=timeout,
        _env_file=None,
    )
    return configuration, public_path, issuer, key_id


def _verify_outgoing_token(request, public_path, issuer, key_id):
    token = request.headers["Authorization"].removeprefix("Bearer ")
    principal = verify_service_jwt(
        token,
        ServiceAuthConfig(
            service_identity="document",
            issuer=issuer,
            key_id=key_id,
            private_key_file=None,
            trusted_keys_json=json.dumps(
                {
                    key_id: {
                        "issuer": issuer,
                        "subject": "document",
                        "public_key_file": str(public_path),
                        "audiences": [CORE_AUTHORIZATION_AUDIENCE],
                        "scopes": [CORE_AUTHORIZATION_SCOPE],
                    }
                }
            ),
            expected_audience="document",
        ),
        required_scopes={CORE_AUTHORIZATION_SCOPE},
        audience=CORE_AUTHORIZATION_AUDIENCE,
    )
    assert principal.service_id == "document"
    assert principal.audience == "core"
    assert principal.scopes == {"core:check_access"}


def test_inbound_and_outbound_share_one_document_service_auth_config_adapter():
    assert document_auth.service_auth_config is service_auth_config
    assert core_authorization_module.service_auth_config is service_auth_config

    configuration = Settings(
        service_jwt_identity="document",
        service_jwt_issuer="urn:test:document",
        service_jwt_key_id="test-document-key",
        service_jwt_private_key_file="C:/test/document-private.pem",
        service_jwt_trusted_keys_json='{"test-key":{}}',
        service_jwt_expected_audience="document",
        service_jwt_issued_audiences=["core"],
        service_jwt_issued_scopes=["core:check_access"],
        service_jwt_ttl_seconds=120,
        service_jwt_clock_skew_seconds=12,
        _env_file=None,
    )
    adapted = service_auth_config(configuration)
    assert adapted.service_identity == "document"
    assert adapted.issuer == "urn:test:document"
    assert adapted.key_id == "test-document-key"
    assert adapted.private_key_file == str(configuration.service_jwt_private_key_file)
    assert adapted.trusted_keys_json == '{"test-key":{}}'
    assert adapted.expected_audience == "document"
    assert adapted.issued_audiences == ("core",)
    assert adapted.issued_scopes == ("core:check_access",)
    assert adapted.ttl_seconds == 120
    assert adapted.clock_skew_seconds == 12


def test_core_client_uses_shared_jwt_contract_and_exact_allowlisted_request(tmp_path):
    configuration, public_path, issuer, key_id = _client_settings(tmp_path)
    correlation_id = uuid4()
    user_id = uuid4()
    classroom_id = uuid4()
    observed = []

    async def upstream(request):
        observed.append(request)
        _verify_outgoing_token(request, public_path, issuer, key_id)
        return httpx.Response(
            200,
            json={"allowed": True},
            headers={"X-Correlation-ID": str(correlation_id)},
        )

    client = CoreAuthorizationClient(configuration, transport=httpx.MockTransport(upstream))
    allowed = asyncio.run(
        client.check_class_action(
            user_id=user_id,
            classroom_id=classroom_id,
            action=DocumentAuthorizationAction.DOCUMENT_READ,
            correlation_id=correlation_id,
        )
    )

    assert allowed is True
    request = observed[0]
    assert request.method == "POST"
    assert request.url == "http://core:8000/internal/v1/authorization/check"
    assert json.loads(request.content) == {
        "user_id": str(user_id),
        "resource_type": "class",
        "resource_id": str(classroom_id),
        "action": "DOCUMENT_READ",
    }
    assert request.headers["X-Request-ID"] == str(correlation_id)
    assert request.headers["X-Correlation-ID"] == str(correlation_id)
    timeout = request.extensions["timeout"]
    assert all(value is not None and value > 0 for value in timeout.values())


def test_business_deny_is_false_but_dependency_failures_raise_and_do_not_retry(tmp_path):
    configuration, _public_path, _issuer, _key_id = _client_settings(tmp_path)
    counts = {"denied": 0, "unavailable": 0}

    async def denied(_request):
        counts["denied"] += 1
        return httpx.Response(
            200,
            json={"allowed": False},
            headers={"X-Correlation-ID": str(correlation_id)},
        )

    async def unavailable(_request):
        counts["unavailable"] += 1
        return httpx.Response(503, json={"error": {"code": "SERVICE_UNAVAILABLE"}})

    correlation_id = uuid4()
    arguments = {
        "user_id": uuid4(),
        "classroom_id": uuid4(),
        "action": DocumentAuthorizationAction.DOCUMENT_SHARE,
        "correlation_id": correlation_id,
    }
    denied_client = CoreAuthorizationClient(configuration, transport=httpx.MockTransport(denied))
    assert asyncio.run(denied_client.check_class_action(**arguments)) is False
    unavailable_client = CoreAuthorizationClient(
        configuration, transport=httpx.MockTransport(unavailable)
    )
    with pytest.raises(CoreAuthorizationUnavailable):
        asyncio.run(unavailable_client.check_class_action(**arguments))
    assert asyncio.run(denied_client.check_class_action(**arguments)) is False
    assert counts == {"denied": 2, "unavailable": 1}


@pytest.mark.parametrize(
    "response_factory,exception",
    [
        (
            lambda request_id: httpx.Response(
                200, json={"allowed": "yes"}, headers={"X-Correlation-ID": request_id}
            ),
            CoreAuthorizationProtocolError,
        ),
        (
            lambda request_id: httpx.Response(
                200,
                json={"allowed": True, "user": "untrusted"},
                headers={"X-Correlation-ID": request_id},
            ),
            CoreAuthorizationProtocolError,
        ),
        (
            lambda _request_id: httpx.Response(200, content=b"not-json"),
            CoreAuthorizationProtocolError,
        ),
        (
            lambda _request_id: httpx.Response(
                200, json={"allowed": True}, headers={"X-Correlation-ID": str(uuid4())}
            ),
            CoreAuthorizationProtocolError,
        ),
    ],
)
def test_malformed_or_uncorrelated_core_response_fails_closed(
    tmp_path, response_factory, exception
):
    configuration, _public_path, _issuer, _key_id = _client_settings(tmp_path)
    correlation_id = uuid4()

    async def upstream(_request):
        return response_factory(str(correlation_id))

    client = CoreAuthorizationClient(configuration, transport=httpx.MockTransport(upstream))
    with pytest.raises(exception):
        asyncio.run(
            client.check_class_action(
                user_id=uuid4(),
                classroom_id=uuid4(),
                action=DocumentAuthorizationAction.DOCUMENT_MANAGE,
                correlation_id=correlation_id,
            )
        )


def test_core_timeout_is_required_and_service_actions_are_a_closed_set(tmp_path):
    configuration, _public_path, _issuer, _key_id = _client_settings(tmp_path, timeout=None)
    client = CoreAuthorizationClient(configuration, transport=httpx.MockTransport(lambda _: None))
    with pytest.raises(CoreAuthorizationConfigurationError):
        asyncio.run(
            client.check_class_action(
                user_id=uuid4(),
                classroom_id=uuid4(),
                action=DocumentAuthorizationAction.DOCUMENT_READ,
            )
        )
    assert {action.value for action in DocumentAuthorizationAction} == {
        "DOCUMENT_READ",
        "DOCUMENT_SHARE",
        "DOCUMENT_MANAGE",
    }
    with pytest.raises(ValueError, match="finite positive"):
        Settings(core_authorization_timeout_seconds=float("inf"), _env_file=None)

    invalid_timeout = _client_settings(tmp_path, timeout=1.0)[0].model_copy(
        update={"core_authorization_timeout_seconds": float("inf")}
    )
    with pytest.raises(CoreAuthorizationConfigurationError):
        asyncio.run(
            CoreAuthorizationClient(invalid_timeout).check_class_action(
                user_id=uuid4(),
                classroom_id=uuid4(),
                action=DocumentAuthorizationAction.DOCUMENT_READ,
            )
        )

    for invalid_url in (
        "https://user:password@core:8000",
        "http://core:8000/api/v1",
        "http://core:bad-port",
        "http://core:8000?target=other",
    ):
        with pytest.raises(ValueError):
            Settings(core_api_url=invalid_url, _env_file=None)


def test_core_transport_adapter_has_no_core_or_database_imports():
    source = Path(__file__).parents[1] / "src" / "document_service" / "core_authorization.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    imported_modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_modules.add(node.module)

    assert not any(
        module == forbidden or module.startswith(f"{forbidden}.")
        for module in imported_modules
        for forbidden in ("app", "core", "sqlalchemy", "document_service.db")
    )
