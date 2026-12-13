"""Executable AI side of the Document <-> AI contract.

Document owns the example responses and outbox requests in
``services/document/tests/contracts/ai`` and checks them against what it really
produces; here AI parses the same files with its own models. AI owns the locate
request example and checks it against what ``HttpDocumentClient`` really sends.
"""

import asyncio
import json
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from rag.indexing.canonical_text import PROJECTION_VERSION

from app.config import Settings
from app.integrations.document_client import ActiveGrant, GrantSnapshot, HttpDocumentClient
from app.main import create_app
from app.modules.indexing.router import IndexBuildTrigger

AI_EXAMPLES = Path(__file__).resolve().parent / "contracts" / "document"
DOCUMENT_EXAMPLES = Path(__file__).resolve().parents[2] / "document" / "tests" / "contracts" / "ai"


def _document_example(name: str):
    path = DOCUMENT_EXAMPLES / name
    if not path.exists():
        pytest.skip("Document service is not checked out next to ai")
    return json.loads(path.read_text(encoding="utf-8"))


def _keys(value):
    if isinstance(value, dict):
        return {key: _keys(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_keys(value[0])] if value else []
    return None


def _settings() -> Settings:
    return Settings(
        ai_database_url=None,
        document_mode="http",
        document_api_url="http://document.test",
        document_service_key="doc-secret-key",
        document_locate_path="/internal/v1/documents/locate",  # compose.full.yaml default
    )


def _client(handler) -> tuple[httpx.AsyncClient, HttpDocumentClient]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return http, HttpDocumentClient(http, _settings())


def test_document_active_grants_example_parses_with_ai_models():
    example = _document_example("active_grants_response.json")
    item = example["items"][0]

    async def run():
        http, client = _client(lambda _request: httpx.Response(200, json=example))
        async with http:
            return await client.active_grants(
                UUID(example["class_id"]), UUID(item["school_id"]), "contract"
            )

    snapshot = asyncio.run(run())
    version_id = UUID(item["serving_version_id"])
    assert [grant.document_version_id for grant in snapshot.grants] == [version_id]
    assert snapshot.canonical_sha256(version_id) == item["canonical_sha256"]


def test_locate_request_example_matches_what_ai_sends_and_response_parses():
    request_example = json.loads((AI_EXAMPLES / "locate_request.json").read_text("utf-8"))
    assert request_example["projection_version"] == PROJECTION_VERSION
    response_example = _document_example("locate_response.json")
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=response_example)

    grant = ActiveGrant(
        document_id=UUID("0b7e5c1a-2d3f-4e5a-8b6c-7d8e9f0a1b2c"),
        document_version_id=UUID(request_example["document_version_id"]),
        source_id=request_example["source_id"],
    )
    snapshot = GrantSnapshot(
        class_id=UUID(request_example["class_id"]),
        school_id=UUID(request_example["school_id"]),
        grants=(grant,),
    )

    async def run():
        http, client = _client(handler)
        async with http:
            return await client.locate(
                snapshot.class_id,
                snapshot.school_id,
                grant,
                tuple(tuple(span) for span in request_example["source_spans"]),
                "contract",
                verified_snapshot=snapshot,
            )

    location = asyncio.run(run())
    assert sent == [request_example]
    assert location is not None
    assert location.page == response_example["location"]["page"]
    assert location.section == response_example["location"]["section"]


def test_document_outbox_requests_reach_ai_routes():
    examples = _document_example("outbox_requests.json")
    published = examples["document.version.published"]
    IndexBuildTrigger.model_validate(published["body"])  # extra="forbid"
    paths = create_app(Settings(ai_database_url=None)).openapi()["paths"]
    for example in examples.values():
        assert example["method"].lower() in paths.get(example["path"], {})
