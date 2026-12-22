"""Executable AI side of the Document <-> AI contract.

Document owns the example responses and outbox requests in
``services/document/tests/contracts/ai`` and checks them against what it really
produces; here AI parses the same files with its own models. AI owns the locate
request example and checks it against what ``HttpDocumentClient`` really sends.
"""

import asyncio
import json
from pathlib import Path
from uuid import uuid4

import httpx
import jwt
import pytest

from app.config import Settings
from app.integrations.document_client import ActiveGrant, GrantSnapshot, HttpDocumentClient
from app.main import create_app
from app.modules.indexing.router import IndexBuildTrigger

DOCUMENT_EXAMPLES = Path(__file__).resolve().parents[2] / "document" / "tests" / "contracts" / "ai"


def _document_example(name: str):
    path = DOCUMENT_EXAMPLES / name
    if not path.exists():
        pytest.skip("Document service is not checked out next to ai")
    return json.loads(path.read_text(encoding="utf-8"))


def _settings(ai_service_auth) -> Settings:
    return Settings(
        ai_database_url=None,
        document_mode="http",
        document_api_url="http://document.test",
        **ai_service_auth,
    )


def _client(handler, settings: Settings) -> tuple[httpx.AsyncClient, HttpDocumentClient]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return http, HttpDocumentClient(http, settings)


def test_document_rag_scope_uses_service_jwt_and_parses_versioned_grants(ai_service_auth):
    class_id, school_id = uuid4(), uuid4()
    document_id, version_id = uuid4(), uuid4()
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.method == "GET"
        assert request.url.path == f"/internal/v1/classrooms/{class_id}/rag-scope"
        assert "X-Service-Key" not in request.headers
        claims = jwt.decode(
            request.headers["Authorization"].removeprefix("Bearer "),
            options={"verify_signature": False},
        )
        assert claims["aud"] == "document"
        assert claims["scope"] == ["document:rag_scope:read"]
        return httpx.Response(
            200,
            json={
                "classroom_id": str(class_id),
                "documents": [
                    {
                        "document_id": str(document_id),
                        "version_id": str(version_id),
                        "index_ref": "generation/document/version/index",
                    }
                ],
            },
        )

    async def run():
        http, client = _client(handler, _settings(ai_service_auth))
        async with http:
            return await client.active_grants(class_id, school_id, "contract")

    snapshot = asyncio.run(run())
    assert [grant.document_version_id for grant in snapshot.grants] == [version_id]
    assert snapshot.grants[0].source_id == str(version_id)
    assert snapshot.grants[0].index_ref == "generation/document/version/index"
    assert snapshot.school_id == school_id
    assert len(requests) == 1


def test_document_citation_revalidates_scope_before_returning_location(ai_service_auth):
    class_id, school_id = uuid4(), uuid4()
    document_id, version_id = uuid4(), uuid4()
    grant = ActiveGrant(
        document_id=document_id,
        document_version_id=version_id,
        source_id=str(version_id),
        index_ref="generation/document/version/index",
    )
    snapshot = GrantSnapshot(class_id=class_id, school_id=school_id, grants=(grant,))
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        assert request.method == "POST"
        assert request.url.path == "/internal/v1/rag-scope/validate"
        claims = jwt.decode(
            request.headers["Authorization"].removeprefix("Bearer "),
            options={"verify_signature": False},
        )
        assert claims["aud"] == "document"
        assert claims["scope"] == ["document:rag_scope:validate"]
        payload = json.loads(request.content)
        assert payload == {
            "classroom_id": str(class_id),
            "documents": [
                {
                    "document_id": str(document_id),
                    "version_id": str(version_id),
                    "index_ref": "generation/document/version/index",
                    "title": None,
                }
            ],
        }
        return httpx.Response(200, json={"valid": True, "invalid_documents": []})

    async def run():
        http, client = _client(handler, _settings(ai_service_auth))
        async with http:
            return await client.locate(
                class_id,
                school_id,
                grant,
                ((0, 10),),
                "contract",
                verified_snapshot=snapshot,
            )

    location = asyncio.run(run())
    assert len(sent) == 1
    assert location is not None and location.document_name == "Tài liệu lớp học"
    assert location.page is None


def test_document_citation_fails_closed_when_scope_is_revoked(ai_service_auth):
    class_id, school_id = uuid4(), uuid4()
    version_id = uuid4()
    grant = ActiveGrant(
        document_id=uuid4(),
        document_version_id=version_id,
        source_id=str(version_id),
        index_ref="generation/document/version/index",
    )
    snapshot = GrantSnapshot(class_id=class_id, school_id=school_id, grants=(grant,))

    async def run():
        http, client = _client(
            lambda _request: httpx.Response(
                200,
                json={
                    "valid": False,
                    "invalid_documents": [
                        {
                            "document_id": str(grant.document_id),
                            "version_id": str(version_id),
                            "index_ref": grant.index_ref,
                        }
                    ],
                },
            ),
            _settings(ai_service_auth),
        )
        async with http:
            return await client.locate(
                class_id,
                school_id,
                grant,
                ((0, 10),),
                "contract",
                verified_snapshot=snapshot,
            )

    from app.common.errors import AppError

    with pytest.raises(AppError) as error:
        asyncio.run(run())
    assert error.value.status_code == 404


def test_document_outbox_requests_reach_ai_routes():
    examples = _document_example("outbox_requests.json")
    published = examples["document.version.published"]
    IndexBuildTrigger.model_validate(published["body"])  # extra="forbid"
    paths = create_app(Settings(ai_database_url=None)).openapi()["paths"]
    for example in examples.values():
        assert example["method"].lower() in paths.get(example["path"], {})
