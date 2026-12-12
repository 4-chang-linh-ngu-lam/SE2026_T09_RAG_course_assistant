import asyncio
import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from lumi_service_auth import verify_service_jwt

from document_service.ai_client import (
    AI_AUDIENCE,
    AI_INGESTION_SUBMIT_SCOPE,
    AIIdempotencyConflict,
    AIJobStatus,
    AIProtocolError,
    AIUnavailable,
    HttpAIClient,
    IngestionRequest,
    MockAIClient,
)
from document_service.config import Settings
from document_service.service_auth import service_auth_config


def _http_settings(tmp_path: Path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_path = tmp_path / "document-private.pem"
    public_path = tmp_path / "document-public.pem"
    private_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    public_path.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    issuer = "urn:lumi:test:document"
    kid = "document-key"
    scopes = [AI_INGESTION_SUBMIT_SCOPE, "ai:ingestion:status"]
    config = Settings(
        environment="testing",
        ai_mode="http",
        ai_api_url="http://ai:8200",
        document_internal_url="http://document:8100",
        service_jwt_identity="document",
        service_jwt_issuer=issuer,
        service_jwt_key_id=kid,
        service_jwt_private_key_file=private_path,
        service_jwt_expected_audience="document",
        service_jwt_issued_audiences=["ai"],
        service_jwt_issued_scopes=scopes,
        service_jwt_trusted_keys_json=json.dumps(
            {
                kid: {
                    "issuer": issuer,
                    "subject": "document",
                    "public_key_file": str(public_path),
                    "audiences": ["ai"],
                    "scopes": scopes,
                }
            }
        ),
        _env_file=None,
    )
    return config, public_path, issuer, kid


def _request():
    return IngestionRequest(
        local_job_id=uuid4(),
        document_id=uuid4(),
        version_id=uuid4(),
        idempotency_key=f"upload-{uuid4()}",
        correlation_id=uuid4(),
    )


def test_http_client_uses_idempotency_service_jwt_and_document_job_file_contract(tmp_path):
    configuration, public_path, issuer, kid = _http_settings(tmp_path)
    request = _request()
    observed = []

    async def upstream(http_request):
        observed.append(http_request)
        token = http_request.headers["Authorization"].removeprefix("Bearer ")
        principal = verify_service_jwt(
            token,
            service_auth_config(configuration),
            required_scopes={AI_INGESTION_SUBMIT_SCOPE},
            audience=AI_AUDIENCE,
        )
        assert principal.service_id == "document"
        payload = json.loads(http_request.content)
        assert payload == {
            "local_job_id": str(request.local_job_id),
            "document_id": str(request.document_id),
            "version_id": str(request.version_id),
            "file_url": f"http://document:8100/internal/v1/versions/{request.version_id}/file",
            "file_headers": {"X-Ingestion-Job-ID": str(request.local_job_id)},
        }
        return httpx.Response(
            202,
            json={
                "job_id": "ai-job-1",
                "local_job_id": str(request.local_job_id),
                "document_id": str(request.document_id),
                "version_id": str(request.version_id),
                "status": "PROCESSING",
            },
            headers={"X-Correlation-ID": str(request.correlation_id)},
        )

    client = HttpAIClient(
        configuration, client=httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    )
    try:
        result = asyncio.run(client.submit_ingestion(request))
        replay = asyncio.run(client.submit_ingestion(request))
    finally:
        asyncio.run(client._client.aclose())

    assert result.remote_job_id == "ai-job-1"
    assert replay.remote_job_id == result.remote_job_id
    assert result.status == AIJobStatus.PROCESSING
    assert [item.headers["Idempotency-Key"] for item in observed] == [
        str(request.local_job_id),
        str(request.local_job_id),
    ]
    assert all(item.headers["Idempotency-Key"] != request.idempotency_key for item in observed)
    assert observed[0].headers["X-Correlation-ID"] == str(request.correlation_id)
    assert all(
        value is not None and value > 0 for value in observed[0].extensions["timeout"].values()
    )
    assert public_path.exists() and issuer and kid


def test_http_client_rejects_identity_mismatch_and_preserves_retry_after(tmp_path):
    configuration, *_ = _http_settings(tmp_path)
    request = _request()

    async def mismatched(_http_request):
        return httpx.Response(
            200,
            json={
                "job_id": "ai-job-1",
                "local_job_id": str(request.local_job_id),
                "document_id": str(uuid4()),
                "version_id": str(request.version_id),
                "status": "PROCESSING",
            },
            headers={"X-Correlation-ID": str(request.correlation_id)},
        )

    client = HttpAIClient(configuration, transport=httpx.MockTransport(mismatched))
    with pytest.raises(AIProtocolError):
        asyncio.run(client.submit_ingestion(request))

    async def limited(_http_request):
        return httpx.Response(429, headers={"Retry-After": "17"})

    client = HttpAIClient(configuration, transport=httpx.MockTransport(limited))
    with pytest.raises(AIUnavailable) as error:
        asyncio.run(client.submit_ingestion(request))
    assert error.value.retry_after_seconds == 17


def test_http_client_treats_malformed_submit_response_as_unknown_outcome(tmp_path):
    configuration, *_ = _http_settings(tmp_path)
    request = _request()
    client = HttpAIClient(
        configuration,
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                202,
                json={"accepted": True},
                headers={"X-Correlation-ID": str(request.correlation_id)},
            )
        ),
    )
    with pytest.raises(AIUnavailable):
        asyncio.run(client.submit_ingestion(request))


def test_mock_ai_replays_same_key_and_rejects_conflicting_payload():
    request = _request()
    ai = MockAIClient()
    first = asyncio.run(ai.submit_ingestion(request))
    replay = asyncio.run(ai.submit_ingestion(request))
    assert replay.remote_job_id == first.remote_job_id

    conflicting = IngestionRequest(
        local_job_id=request.local_job_id,
        document_id=request.document_id,
        version_id=uuid4(),
        idempotency_key=request.idempotency_key,
        correlation_id=request.correlation_id,
    )
    with pytest.raises(AIIdempotencyConflict):
        asyncio.run(ai.submit_ingestion(conflicting))


def test_mock_ai_cannot_be_selected_in_production():
    with pytest.raises(ValueError, match="Mock AI is not allowed"):
        Settings(environment="production", ai_mode="mock", _env_file=None)
