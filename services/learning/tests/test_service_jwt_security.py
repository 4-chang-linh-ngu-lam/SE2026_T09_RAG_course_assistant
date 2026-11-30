import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from lumi_service_auth import ServiceAuthConfig, issue_service_jwt

from learning_service.config import Settings
from learning_service.errors import register_error_handlers
from learning_service.internal_auth import require_service_jwt

_D6_SCOPE = "learning:assessment-policy:check"


@pytest.fixture
def service_jwt_fixture(tmp_path):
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
    trusted = {
        key_id: {
            "issuer": f"urn:lumi:test:{caller}",
            "subject": caller,
            "public_key_file": str(public_path),
            "audiences": ["learning", "document"],
            "scopes": [_D6_SCOPE, "other:scope"],
        }
        for key_id, caller in (("ai-key", "ai"), ("document-key", "document"))
    }
    configuration = Settings(
        service_jwt_identity="learning",
        service_jwt_expected_audience="learning",
        service_jwt_trusted_keys_json=json.dumps(trusted),
        _env_file=None,
    )
    signer = ServiceAuthConfig(
        service_identity="ai",
        issuer="urn:lumi:test:ai",
        key_id="ai-key",
        private_key_file=str(private_path),
        trusted_keys_json=json.dumps(trusted),
        expected_audience="learning",
        issued_audiences=("learning", "document"),
        issued_scopes=(_D6_SCOPE, "other:scope"),
        ttl_seconds=300,
        clock_skew_seconds=0,
    )
    return configuration, signer, private_path


def token(signer, *, subject="ai", audience="learning", scope=_D6_SCOPE):
    if subject != "ai":
        signer = ServiceAuthConfig(
            service_identity=subject,
            issuer=f"urn:lumi:test:{subject}",
            key_id=f"{subject}-key",
            private_key_file=signer.private_key_file,
            trusted_keys_json=signer.trusted_keys_json,
            expected_audience="learning",
            issued_audiences=signer.issued_audiences,
            issued_scopes=signer.issued_scopes,
            ttl_seconds=signer.ttl_seconds,
            clock_skew_seconds=signer.clock_skew_seconds,
        )
    return issue_service_jwt(signer, audience=audience, scopes={scope})


def client(configuration):
    app = FastAPI()
    register_error_handlers(app)
    dependency = require_service_jwt(
        scopes={_D6_SCOPE}, callers={"ai"}, configuration=configuration
    )

    @app.get("/internal-probe")
    def probe(_principal=Depends(dependency)):  # noqa: B008 - FastAPI dependency declaration.
        return {"allowed": True}

    return TestClient(app)


def test_d6_service_jwt_requires_learning_audience_scope_and_ai_caller(service_jwt_fixture):
    configuration, signer, _private_path = service_jwt_fixture
    test_client = client(configuration)
    allowed = test_client.get(
        "/internal-probe", headers={"Authorization": f"Bearer {token(signer)}"}
    )
    wrong_audience = test_client.get(
        "/internal-probe",
        headers={"Authorization": f"Bearer {token(signer, audience='document')}"},
    )
    wrong_scope = test_client.get(
        "/internal-probe",
        headers={"Authorization": f"Bearer {token(signer, scope='other:scope')}"},
    )
    wrong_caller = test_client.get(
        "/internal-probe",
        headers={"Authorization": f"Bearer {token(signer, subject='document')}"},
    )

    assert allowed.status_code == 200
    assert wrong_audience.status_code == 401
    assert wrong_scope.status_code == 403
    assert wrong_caller.status_code == 403
