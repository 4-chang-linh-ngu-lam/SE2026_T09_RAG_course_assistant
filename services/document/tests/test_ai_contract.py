"""Executable Document side of the Document <-> AI contract.

The example payloads in ``tests/contracts/ai`` are what AI's tests parse with AI's
own models (``services/ai/tests/test_document_contract.py``). Here each one must
have exactly the keys Document produces today, so renaming or dropping a field
fails one side or the other instead of passing both on hand-written copies.
"""

import json
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from conftest import INTERNAL_KEY, bearer, class_documents, internal_grants
from test_locate_and_outbox_relay import _store_multipage_canonical

from app.common.config import Settings
from app.common.outbox import record_outbox_event
from app.modules.grants.schemas import ActiveGrantsResponse, LocateRequest, LocationResponseDTO
from app.modules.versions.public import PROJECTION_VERSION
from app.worker import build_outbox_publisher, relay_outbox_events

CONTRACTS = Path(__file__).resolve().parent / "contracts" / "ai"
AI_LOCATE_REQUEST = (
    Path(__file__).resolve().parents[2]
    / "ai"
    / "tests"
    / "contracts"
    / "document"
    / "locate_request.json"
)


def _example(name: str):
    return json.loads((CONTRACTS / name).read_text(encoding="utf-8"))


def _keys(value):
    """Recursive key structure; lists are described by their first element."""
    if isinstance(value, dict):
        return {key: _keys(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_keys(value[0])] if value else []
    return None


@pytest.fixture
def granted_version(client, core, upload, db_session, storage):
    response = upload(title="Giải tích 12")
    assert response.status_code == 201, response.text
    document = response.json()
    version_id = document["latest_version"]["id"]
    _store_multipage_canonical(db_session, storage, version_id, file_type="PDF")
    granted = client.post(
        f"{class_documents(core.class_id)}/grants",
        json={"document_id": document["id"]},
        headers=bearer("primary"),
    )
    assert granted.status_code == 201, granted.text
    return document, version_id


def test_active_grants_example_matches_the_real_response(client, core, granted_version):
    example = _example("active_grants_response.json")
    ActiveGrantsResponse.model_validate(example)
    response = client.get(
        internal_grants(core.class_id),
        params={"school_id": str(core.school_id)},
        headers=INTERNAL_KEY,
    )
    assert response.status_code == 200, response.text
    real = response.json()
    assert real["items"], "the granted version must be listed"
    assert _keys(real) == _keys(example)
    # AI keys its canonical cache on this digest (services/ai document_client.py).
    assert len(real["items"][0]["canonical_sha256"]) == 64


def test_locate_example_matches_the_real_response(client, core, granted_version):
    example = _example("locate_response.json")
    LocationResponseDTO.model_validate(example)
    _document, version_id = granted_version
    payload = {
        "class_id": str(core.class_id),
        "school_id": str(core.school_id),
        "document_version_id": version_id,
        "source_id": version_id,
        "source_spans": [[52, 70]],
        "projection_version": PROJECTION_VERSION,
    }
    response = client.post("/internal/v1/documents/locate", json=payload, headers=INTERNAL_KEY)
    assert response.status_code == 200, response.text
    assert _keys(response.json()) == _keys(example)


def test_locate_refuses_offsets_from_another_projection(client, core, granted_version):
    _document, version_id = granted_version
    payload = {
        "class_id": str(core.class_id),
        "school_id": str(core.school_id),
        "document_version_id": version_id,
        "source_id": version_id,
        "source_spans": [[52, 70]],
    }
    url = "/internal/v1/documents/locate"
    # Callers that predate the field keep working.
    assert client.post(url, json=payload, headers=INTERNAL_KEY).status_code == 200
    stale = {**payload, "projection_version": "idp-canonical-projection-1"}
    assert client.post(url, json=stale, headers=INTERNAL_KEY).status_code == 409


def test_ai_locate_request_is_accepted_by_document():
    if not AI_LOCATE_REQUEST.exists():
        pytest.skip("AI service is not checked out next to document")
    request = json.loads(AI_LOCATE_REQUEST.read_text(encoding="utf-8"))
    parsed = LocateRequest.model_validate(request)  # extra="forbid": a new AI field fails here
    assert parsed.projection_version == PROJECTION_VERSION


def test_outbox_examples_match_what_the_relay_sends(db_session, core, granted_version):
    examples = _example("outbox_requests.json")
    document, version_id = granted_version
    document_id = UUID(document["id"])
    digest = examples["document.version.published"]["body"]["canonical_sha256"]
    sent: list[tuple[str, str, object]] = []

    def ai(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        sent.append((request.method, request.url.path, body))
        return httpx.Response(202)

    with db_session() as session:
        record_outbox_event(
            session,
            "document.version.published",
            document_id,
            1,
            {
                "school_id": core.school_id,
                "document_id": document_id,
                "version_id": UUID(version_id),
                "canonical_sha256": digest,
            },
        )
        record_outbox_event(
            session, "document.deleted", document_id, 2, {"document_id": document_id}
        )
        session.commit()
    config = Settings(ai_api_url="http://ai.test", ai_internal_service_secret="ai-secret")
    with httpx.Client(transport=httpx.MockTransport(ai)) as http:
        publisher = build_outbox_publisher(config, db_session, http_client=http)
        relay_outbox_events(db_session, publisher=publisher)

    expected = []
    for event_type in ("document.version.published", "document.deleted"):
        example = examples[event_type]
        body = example["body"]
        if body is not None:
            body = {**body, "document_id": str(document_id)}
        expected.append(
            (example["method"], example["path"].format(document_version_id=version_id), body)
        )
    # Events stamped in the same instant may relay in either order.
    assert sorted(sent, key=lambda call: call[1]) == sorted(expected, key=lambda call: call[1])
