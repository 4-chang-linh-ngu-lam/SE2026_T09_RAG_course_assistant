import asyncio
import json
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from learning_service.config import Settings
from learning_service.core_clients import CoreAuthorizationClient, CoreClientUnavailable

SCHOOL_SCOPE = "core:analytics:school-class-ids:read"


def configuration(tmp_path):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_path = tmp_path / "learning-private.pem"
    private_path.write_bytes(
        private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return Settings(
        environment="testing",
        core_api_url="https://core.example",
        service_jwt_identity="learning",
        service_jwt_issuer="urn:lumi:service:learning",
        service_jwt_key_id="learning-key",
        service_jwt_private_key_file=str(private_path),
        service_jwt_expected_audience="learning",
        service_jwt_issued_audiences=["core"],
        service_jwt_issued_scopes=[SCHOOL_SCOPE],
        service_jwt_clock_skew_seconds=0,
        _env_file=None,
    )


def test_school_class_id_client_uses_scoped_service_jwt_and_exact_admin_request(tmp_path):
    settings = configuration(tmp_path)
    admin_id, school_id = uuid4(), uuid4()
    class_ids = [uuid4(), uuid4()]
    observed = {}

    def handle(request):
        observed["path"] = request.url.path
        observed["payload"] = json.loads(request.content)
        observed["correlation_id"] = request.headers["X-Correlation-ID"]
        observed["claims"] = jwt.decode(
            request.headers["Authorization"].removeprefix("Bearer "),
            options={"verify_signature": False, "verify_aud": False},
        )
        return httpx.Response(
            200,
            json={"class_ids": [str(class_id) for class_id in class_ids]},
            headers={"X-Correlation-ID": observed["correlation_id"]},
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http_client:
            adapter = CoreAuthorizationClient(settings, client=http_client)
            return await adapter.school_class_ids(admin_id, school_id)

    assert asyncio.run(run()) == class_ids
    assert observed["path"] == "/internal/v1/analytics/school-class-ids"
    assert observed["payload"] == {
        "admin_user_id": str(admin_id),
        "school_id": str(school_id),
    }
    assert observed["claims"]["sub"] == "learning"
    assert observed["claims"]["aud"] == "core"
    assert observed["claims"]["scope"] == [SCHOOL_SCOPE]


def test_school_class_id_client_fails_closed_on_malformed_or_broadened_scope_response(tmp_path):
    settings = configuration(tmp_path)
    invalid_responses = [
        {"class_ids": ["not-a-uuid"]},
        {"class_ids": [str(uuid4()), str(uuid4())], "school_id": str(uuid4())},
    ]

    for response_body in invalid_responses:
        async def run(body=response_body):
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(
                    lambda request: httpx.Response(
                        200,
                        json=body,
                        headers={"X-Correlation-ID": request.headers["X-Correlation-ID"]},
                    )
                )
            ) as http_client:
                adapter = CoreAuthorizationClient(settings, client=http_client)
                return await adapter.school_class_ids(uuid4(), uuid4())

        with pytest.raises(CoreClientUnavailable):
            asyncio.run(run())
