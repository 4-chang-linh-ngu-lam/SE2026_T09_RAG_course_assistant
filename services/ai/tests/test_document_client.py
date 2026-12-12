import asyncio
import json
from uuid import uuid4

import httpx
import pytest

from app.common.errors import AppError
from app.integrations.document_client import (
    ActiveGrant,
    GrantSnapshot,
    HttpDocumentClient,
)


def _jwt_claims(token: str) -> dict:
    import jwt

    return jwt.decode(token, options={"verify_signature": False}, algorithms=["RS256"])


def test_document_scope_uses_service_jwt_and_maps_version_index_refs(service_auth):
    class_id, school_id = uuid4(), uuid4()
    doc_id, version_id = uuid4(), uuid4()
    correlation_id = str(uuid4())
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["method"] = request.method
        seen["correlation"] = request.headers["X-Correlation-ID"]
        seen["claims"] = _jwt_claims(request.headers["Authorization"].removeprefix("Bearer "))
        return httpx.Response(
            200,
            json={
                "classroom_id": str(class_id),
                "documents": [
                    {
                        "document_id": str(doc_id),
                        "version_id": str(version_id),
                        "index_ref": "index-v7",
                    }
                ],
            },
        )

    settings = service_auth.settings(
        document_mode="http",
        document_api_url="http://document.test",
    )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await HttpDocumentClient(client, settings).active_grants(
                class_id, school_id, correlation_id
            )

    snapshot = asyncio.run(run())
    assert seen["path"] == f"/internal/v1/classrooms/{class_id}/rag-scope"
    assert seen["method"] == "GET"
    assert seen["correlation"] == correlation_id
    assert seen["claims"]["aud"] == "document"
    assert seen["claims"]["sub"] == "ai"
    assert seen["claims"]["scope"] == ["document:rag_scope:read"]
    assert snapshot == GrantSnapshot(
        class_id=class_id,
        school_id=school_id,
        grants=(
            ActiveGrant(
                document_id=doc_id,
                document_version_id=version_id,
                source_id=str(version_id),
                index_ref="index-v7",
            ),
        ),
    )


def test_document_scope_rejects_cross_class_or_duplicate_versions(service_auth):
    class_id, school_id = uuid4(), uuid4()
    version_id = uuid4()

    payloads = [
        {"classroom_id": str(uuid4()), "documents": []},
        {
            "classroom_id": str(class_id),
            "documents": [
                {"document_id": str(uuid4()), "version_id": str(version_id), "index_ref": "i1"},
                {"document_id": str(uuid4()), "version_id": str(version_id), "index_ref": "i2"},
            ],
        },
        {"classroom_id": str(class_id), "documents": [], "school_id": str(school_id)},
    ]
    for payload in payloads:
        def handler(_request: httpx.Request, response=payload) -> httpx.Response:
            return httpx.Response(200, json=response)

        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await HttpDocumentClient(
                    client,
                    service_auth.settings(
                        document_mode="http", document_api_url="http://document.test"
                    ),
                ).active_grants(class_id, school_id, str(uuid4()))

        with pytest.raises(AppError) as error:
            asyncio.run(run())
        assert error.value.status_code == 503


def test_document_scope_validation_rechecks_exact_reference_before_citation(service_auth):
    class_id, school_id, doc_id, version_id = (uuid4() for _ in range(4))
    correlation_id = str(uuid4())
    grant = ActiveGrant(
        document_id=doc_id,
        document_version_id=version_id,
        source_id=str(version_id),
        index_ref="index-v9",
    )
    snapshot = GrantSnapshot(class_id=class_id, school_id=school_id, grants=(grant,))
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path == "/internal/v1/rag-scope/validate"
        assert request.method == "POST"
        assert _jwt_claims(request.headers["Authorization"].removeprefix("Bearer "))["scope"] == [
            "document:rag_scope:validate"
        ]
        body = json.loads(request.content)
        assert body == {
            "classroom_id": str(class_id),
            "documents": [
                {
                    "document_id": str(doc_id),
                    "version_id": str(version_id),
                    "index_ref": "index-v9",
                }
            ],
        }
        return httpx.Response(200, json={"valid": True, "invalid_documents": []})

    settings = service_auth.settings(
        document_mode="http", document_api_url="http://document.test"
    )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await HttpDocumentClient(client, settings).locate(
                class_id,
                school_id,
                grant,
                ((10, 20),),
                correlation_id,
                verified_snapshot=snapshot,
            )

    location = asyncio.run(run())
    assert location.document_name == "Tài liệu lớp học"
    assert location.page is None
    assert len(requests) == 1


def test_revoked_document_scope_blocks_citation_and_canonical_endpoint_is_not_guessed(service_auth):
    class_id, school_id, doc_id, version_id = (uuid4() for _ in range(4))
    grant = ActiveGrant(
        document_id=doc_id,
        document_version_id=version_id,
        source_id=str(version_id),
        index_ref="index-v1",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "classroom_id": str(class_id),
                    "documents": [
                        {
                            "document_id": str(doc_id),
                            "version_id": str(version_id),
                            "index_ref": "index-v1",
                        }
                    ],
                },
            )
        return httpx.Response(200, json={"valid": False, "invalid_documents": []})

    settings = service_auth.settings(
        document_mode="http", document_api_url="http://document.test"
    )

    async def validate():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await HttpDocumentClient(client, settings).locate(
                class_id,
                school_id,
                grant,
                ((0, 10),),
                str(uuid4()),
            )

    with pytest.raises(AppError) as denied:
        asyncio.run(validate())
    assert denied.value.status_code == 404

    async def canonical():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await HttpDocumentClient(client, settings).canonical_artifact(grant, str(uuid4()))

    with pytest.raises(AppError) as unavailable:
        asyncio.run(canonical())
    assert unavailable.value.status_code == 503


def test_private_teacher_library_scope_fails_closed_until_document_contract_exists(service_auth):
    async def run():
        async with httpx.AsyncClient() as client:
            await HttpDocumentClient(
                client,
                service_auth.settings(
                    document_mode="http", document_api_url="http://document.test"
                ),
            ).active_grants(uuid4(), uuid4(), str(uuid4()), owner_user_id=uuid4())

    with pytest.raises(AppError) as error:
        asyncio.run(run())
    assert error.value.status_code == 503


def test_index_rebuild_adapter_uses_document_owned_durable_recovery_contract(service_auth):
    document_id, version_id, recovery_key, job_id = (uuid4() for _ in range(4))
    correlation_id = str(uuid4())
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        claims = _jwt_claims(request.headers["Authorization"].removeprefix("Bearer "))
        requests.append((request, claims))
        status = "PROCESSING" if request.method == "POST" else "SUCCEEDED"
        return httpx.Response(
            202 if request.method == "POST" else 200,
            json={
                "recovery_key": str(recovery_key),
                "job_id": str(job_id),
                "document_id": str(document_id),
                "version_id": str(version_id),
                "status": status,
                "index_ref": None if status == "PROCESSING" else "new-index-ref",
                "error_code": None,
                "active_version": True,
                "authorized": True,
                "reused_current": False,
            },
        )

    settings = service_auth.settings(
        document_mode="http", document_api_url="http://document.test"
    )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = HttpDocumentClient(client, settings)
            submitted = await adapter.request_index_rebuild(
                document_id, version_id, recovery_key, "old-index-ref", correlation_id
            )
            polled = await adapter.get_index_rebuild(
                document_id, version_id, job_id, recovery_key, "old-index-ref", correlation_id
            )
            return submitted, polled

    submitted, polled = asyncio.run(run())
    request, claims = requests[0]
    assert request.url.path == f"/internal/v1/versions/{version_id}/index-rebuilds"
    assert request.headers["Idempotency-Key"] == str(recovery_key)
    assert claims["aud"] == "document"
    assert claims["scope"] == ["document:index:rebuild"]
    assert json.loads(request.content) == {
        "recovery_key": str(recovery_key),
        "document_id": str(document_id),
        "expected_index_ref": "old-index-ref",
    }
    status_request, status_claims = requests[1]
    assert status_request.url.path == (
        f"/internal/v1/versions/{version_id}/index-rebuilds/{job_id}"
    )
    assert status_request.url.params["recovery_key"] == str(recovery_key)
    assert status_request.url.params["expected_index_ref"] == "old-index-ref"
    assert status_claims["scope"] == ["document:index:rebuild:status"]
    assert submitted.status == "PROCESSING"
    assert polled.status == "SUCCEEDED"
    assert polled.index_ref == "new-index-ref"


def test_index_rebuild_adapter_fails_closed_on_identity_mismatch(service_auth):
    document_id, version_id, recovery_key = (uuid4() for _ in range(3))
    settings = service_auth.settings(
        document_mode="http", document_api_url="http://document.test"
    )
    response = {
        "recovery_key": str(recovery_key),
        "job_id": str(uuid4()),
        "document_id": str(uuid4()),
        "version_id": str(version_id),
        "status": "PROCESSING",
        "index_ref": None,
        "error_code": None,
        "active_version": True,
        "authorized": True,
        "reused_current": False,
    }

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _request: httpx.Response(202, json=response))
        ) as client:
            return await HttpDocumentClient(client, settings).request_index_rebuild(
                document_id, version_id, recovery_key, "old-index-ref", str(uuid4())
            )

    with pytest.raises(AppError) as error:
        asyncio.run(run())
    assert error.value.status_code == 503
