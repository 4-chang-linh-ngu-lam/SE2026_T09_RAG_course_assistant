import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from lumi_service_auth import ServiceAuthConfig, verify_service_jwt

from app.common.errors import AppError
from app.config import Settings
from app.integrations.service_auth import service_jwt_headers


def test_learning_core_client_headers_use_scoped_service_jwt(tmp_path):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_path = tmp_path / "learning-service.pem"
    private_path.write_bytes(
        private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    settings = Settings(
        _env_file=None,
        service_jwt_identity="learning",
        service_jwt_issuer="urn:lumi:service:learning",
        service_jwt_key_id="learning-test",
        service_jwt_private_key_file=private_path,
        service_jwt_issued_audiences=["core"],
        service_jwt_issued_scopes=["core:check_access"],
    )

    headers = service_jwt_headers(
        settings,
        audience="core",
        scopes={"core:check_access"},
        correlation_id="correlation-test",
    )
    token = headers["Authorization"].removeprefix("Bearer ")
    public_pem = private_key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    trust = json.dumps(
        {
            "learning-test": {
                "issuer": "urn:lumi:service:learning",
                "subject": "learning",
                "public_key_pem": public_pem,
                "audiences": ["core"],
                "scopes": ["core:check_access"],
            }
        }
    )
    verified = verify_service_jwt(
        token,
        ServiceAuthConfig(None, None, None, None, trust, "core"),
        required_scopes={"core:check_access"},
    )

    assert verified.service_id == "learning"
    assert verified.audience == "core"
    assert verified.scopes == {"core:check_access"}
    assert headers["X-Correlation-ID"] == "correlation-test"
    assert "X-Service-Key" not in headers


def test_service_jwt_headers_fail_closed_when_key_file_is_missing():
    settings = Settings(_env_file=None, service_jwt_issued_audiences=["core"], service_jwt_issued_scopes=["core:check_access"])

    with pytest.raises(AppError) as error:
        service_jwt_headers(
            settings,
            audience="core",
            scopes={"core:check_access"},
            correlation_id="correlation-test",
        )
    assert error.value.status_code == 503


def test_learning_settings_read_cloud_run_prefixed_environment(monkeypatch, tmp_path):
    private_key = tmp_path / "service-jwt.pem"
    monkeypatch.setenv("LEARNING_CORE_API_URL", "https://core.example.run.app")
    monkeypatch.setenv("LEARNING_AI_MODE", "http")
    monkeypatch.setenv("LEARNING_AI_API_URL", "https://ai.example.run.app")
    monkeypatch.setenv("LEARNING_DOCUMENT_MODE", "http")
    monkeypatch.setenv("LEARNING_DOCUMENT_API_URL", "https://document.example.run.app")
    monkeypatch.setenv("LEARNING_CLOUD_RUN_IAM_AUTH_ENABLED", "true")
    monkeypatch.setenv("LEARNING_SERVICE_JWT_IDENTITY", "learning")
    monkeypatch.setenv("LEARNING_SERVICE_JWT_ISSUER", "urn:lumi:service:learning")
    monkeypatch.setenv("LEARNING_SERVICE_JWT_KEY_ID", "learning-test")
    monkeypatch.setenv("LEARNING_SERVICE_JWT_PRIVATE_KEY_FILE", str(private_key))
    monkeypatch.setenv("LEARNING_SERVICE_JWT_ISSUED_AUDIENCES", '["core"]')
    monkeypatch.setenv("LEARNING_SERVICE_JWT_ISSUED_SCOPES", '["core:check_access"]')

    config = Settings(_env_file=None)

    assert str(config.core_api_url).rstrip("/") == "https://core.example.run.app"
    assert config.ai_mode == "http"
    assert str(config.ai_api_url).rstrip("/") == "https://ai.example.run.app"
    assert config.document_mode == "http"
    assert str(config.document_api_url).rstrip("/") == "https://document.example.run.app"
    assert config.cloud_run_iam_auth_enabled is True
    assert config.service_jwt_identity == "learning"
    assert config.service_jwt_private_key_file == private_key
    assert config.service_jwt_issued_audiences == ["core"]
    assert config.service_jwt_issued_scopes == ["core:check_access"]
