import asyncio
from uuid import uuid4

import httpx
import pytest

from app.common.errors import AppError
from app.config import Settings
from app.integrations.document_client import ActiveGrant, GrantSnapshot, HttpDocumentClient


def _settings(**overrides) -> Settings:
    defaults = {
        "ai_database_url": None,
        "document_mode": "http",
        "document_api_url": "http://document.test",
        "document_service_key": "doc-secret-key",
    }
    defaults.update(overrides)
    return Settings(**defaults)


def test_http_document_client_parses_document_active_grants_items(ai_service_auth):
    class_id, school_id = uuid4(), uuid4()
    doc_id, version_id = uuid4(), uuid4()
    correlation_id = str(uuid4())
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["bearer"] = request.headers.get("authorization", "").startswith("Bearer ")
        captured["correlation"] = request.headers.get("x-correlation-id")
        return httpx.Response(
            200,
            json={
                "classroom_id": str(class_id),
                "documents": [
                    {
                        "document_id": str(doc_id),
                        "version_id": str(version_id),
                        "index_ref": f"index/{version_id}",
                        "title": "Bài giảng Hình học",
                    }
                ],
            },
        )

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url="http://document.test"
        ) as client:
            return await HttpDocumentClient(client, _settings(**ai_service_auth)).active_grants(
                class_id, school_id, correlation_id
            )

    snapshot = asyncio.run(run())
    assert captured == {
        "path": f"/internal/v1/classrooms/{class_id}/rag-scope",
        "bearer": True,
        "correlation": correlation_id,
    }
    assert snapshot == GrantSnapshot(
        class_id=class_id,
        school_id=school_id,
        grants=(
            ActiveGrant(
                document_id=doc_id,
                document_version_id=version_id,
                source_id=str(version_id),
                index_ref=f"index/{version_id}",
                document_title="Bài giảng Hình học",
            ),
        ),
    )


@pytest.mark.parametrize("case", ["wrong_class", "duplicate_version", "empty"])
def test_http_document_client_fails_closed_on_invalid_active_grants(case: str, ai_service_auth):
    class_id, school_id = uuid4(), uuid4()
    doc_id, version_id = uuid4(), uuid4()
    if case == "wrong_class":
        payload = {"classroom_id": str(uuid4()), "documents": []}
    elif case == "duplicate_version":
        payload = {
            "classroom_id": str(class_id),
            "documents": [
                {
                    "document_id": str(doc_id),
                    "version_id": str(version_id),
                    "index_ref": "idx-1",
                },
                {
                    "document_id": str(uuid4()),
                    "version_id": str(version_id),
                    "index_ref": "idx-2",
                },
            ],
        }
    else:
        payload = {"classroom_id": str(class_id)}

    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler), base_url="http://document.test"
        ) as client:
            await HttpDocumentClient(client, _settings(**ai_service_auth)).active_grants(
                class_id, school_id, str(uuid4())
            )

    with pytest.raises(AppError) as exc:
        asyncio.run(run())
    assert exc.value.status_code == 503
