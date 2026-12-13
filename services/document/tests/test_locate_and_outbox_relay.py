import json
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
from conftest import INTERNAL_KEY, bearer, class_documents
from sqlalchemy import select

from app.common.auth import verify_internal_service_key
from app.common.config import Settings
from app.common.db import utc_now
from app.common.outbox import OutboxEvent, record_outbox_event
from app.model_registry import DocumentVersion
from app.worker import build_outbox_publisher, relay_outbox_events


def _store_multipage_canonical(db_session, storage, version_id: str, *, file_type: str = "PDF"):
    with db_session() as session:
        version = session.get(DocumentVersion, UUID(version_id))
        assert version is not None
        version.processing_status = "SUCCESS"
        version.file_type = file_type
        canonical = {
            "schema_version": "idp-canonical-1",
            "pages": [
                {
                    "page_number": 1,
                    "blocks": [
                        {"type": "SectionHeader", "text": "Chương 1. Mở đầu"},
                        {"type": "Text", "text": "Trang đầu giới thiệu tổng quan."},
                    ],
                },
                {
                    "page_number": 2,
                    "blocks": [
                        {"type": "SectionHeader", "text": "Bài 2. Định lý chính"},
                        {"type": "Text", "text": "Nội dung trọng tâm của bài học nằm tại đây."},
                    ],
                },
            ],
        }
        version.canonical_schema_version = "idp-canonical-1"
        version.canonical_storage_key = f"canonical/{version.id}.json"
        version.canonical_sha256 = storage.save_bytes(
            version.canonical_storage_key, json.dumps(canonical, ensure_ascii=False).encode()
        )
        version.acceptance_mode = "AUTO_PUBLISHED"
        session.commit()
        return version, canonical


def test_internal_locate_resolves_pdf_and_pptx_and_enforces_grants(
    client, core, upload, db_session, storage
):
    up_resp = upload(title="Giải tích 12")
    assert up_resp.status_code == 201, up_resp.text
    doc = up_resp.json()
    version_id = doc["latest_version"]["id"]
    _store_multipage_canonical(db_session, storage, version_id, file_type="PDF")

    grant_resp = client.post(
        f"{class_documents(core.class_id)}/grants",
        json={"document_id": doc["id"]},
        headers=bearer("primary"),
    )
    assert grant_resp.status_code == 201

    # Span starting inside page 2 body text ("Nội dung trọng tâm...")
    page1_len = len("## Chương 1. Mở đầu\n\nTrang đầu giới thiệu tổng quan.")
    p2_heading_len = len("## Bài 2. Định lý chính")
    body_start = page1_len + 2 + p2_heading_len + 2

    payload = {
        "class_id": str(core.class_id),
        "school_id": str(core.school_id),
        "document_version_id": version_id,
        "source_id": version_id,
        "source_spans": [[body_start, body_start + 18]],
    }
    resp = client.post("/internal/v1/documents/locate", json=payload, headers=INTERNAL_KEY)
    assert resp.status_code == 200
    assert resp.json() == {
        "class_id": str(core.class_id),
        "school_id": str(core.school_id),
        "document_version_id": version_id,
        "source_id": version_id,
        "location": {
            "document_name": "Giải tích 12",
            "page": 2,
            "slide": None,
            "section": "Bài 2. Định lý chính",
        },
    }

    # PPTX uses slide instead of page
    _store_multipage_canonical(db_session, storage, version_id, file_type="PPTX")
    resp_pptx = client.post("/internal/v1/documents/locate", json=payload, headers=INTERNAL_KEY)
    assert resp_pptx.status_code == 200
    assert resp_pptx.json()["location"] == {
        "document_name": "Giải tích 12",
        "page": None,
        "slide": 2,
        "section": "Bài 2. Định lý chính",
    }

    # Unauthenticated and wrong scope rejected
    assert client.post("/internal/v1/documents/locate", json=payload).status_code == 401
    client.app.dependency_overrides[verify_internal_service_key] = lambda: {"document:read_grants"}
    assert (
        client.post("/internal/v1/documents/locate", json=payload, headers=INTERNAL_KEY).status_code
        == 403
    )
    client.app.dependency_overrides.pop(verify_internal_service_key)

    # Cross-school rejected fail-closed
    wrong_school = {**payload, "school_id": str(core.other_school_id)}
    assert (
        client.post(
            "/internal/v1/documents/locate", json=wrong_school, headers=INTERNAL_KEY
        ).status_code
        == 404
    )

    # Revoked grant rejected immediately
    del_resp = client.delete(
        f"{class_documents(core.class_id)}/grants/{doc['id']}", headers=bearer("primary")
    )
    assert del_resp.status_code == 204
    assert (
        client.post("/internal/v1/documents/locate", json=payload, headers=INTERNAL_KEY).status_code
        == 404
    )


def test_outbox_relay_notifies_ai_and_retries_on_failure(
    db_session, core, upload, storage
):
    doc = upload(title="Tài liệu outbox").json()
    doc_id = UUID(doc["id"])
    ver_id = UUID(doc["latest_version"]["id"])
    _store_multipage_canonical(db_session, storage, str(ver_id))

    calls: list[tuple[str, dict | None, str]] = []
    fail_first = {"active": True}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Service-Key"] == "ai-internal-secret"
        assert request.headers["X-Correlation-ID"]
        body = json.loads(request.content) if request.content else None
        calls.append((request.url.path, body, request.headers["X-Correlation-ID"]))
        if "/index/build" in request.url.path and fail_first["active"]:
            fail_first["active"] = False
            return httpx.Response(503)
        return httpx.Response(204)

    with db_session() as session:
        record_outbox_event(
            session,
            "document.version.published",
            doc_id,
            1,
            {
                "school_id": core.school_id,
                "document_id": doc_id,
                "version_id": ver_id,
                "canonical_sha256": "a" * 64,
            },
        )
        record_outbox_event(
            session,
            "document.grant.changed",
            core.class_id,
            1,
            {"document_id": doc_id, "is_active": True},
        )
        record_outbox_event(
            session,
            "document.grant.changed",
            core.class_id,
            1,
            {"document_id": doc_id, "is_active": False},
        )
        record_outbox_event(
            session,
            "document.deleted",
            doc_id,
            1,
            {"document_id": doc_id},
        )
        session.commit()

    config = Settings(
        ai_api_url="http://ai.test",
        ai_internal_service_secret="ai-internal-secret",
    )
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        publisher = build_outbox_publisher(config, db_session, http_client=http)
        # First pass: published fails with 503 (backed off), remaining 3 events succeed
        relayed = relay_outbox_events(db_session, publisher=publisher)
        assert relayed == 3

    with db_session() as session:
        events = list(session.scalars(select(OutboxEvent).order_by(OutboxEvent.created_at)))
        pub_ev = next(e for e in events if e.event_type == "document.version.published")
        assert pub_ev.published_at is None
        assert pub_ev.attempts == 1
        assert pub_ev.last_error_code == "OUTBOX_PUBLISH_FAILED"
        # Reset available_at to simulate backoff elapsed
        pub_ev.available_at = utc_now() - timedelta(seconds=1)
        session.commit()

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        publisher = build_outbox_publisher(config, db_session, http_client=http)
        assert relay_outbox_events(db_session, publisher=publisher) == 1

    # Verify paths notified: published build (failed once, retried once), revoke invalidation, deleted index cleanup.
    # Granted (is_active=True) did NOT trigger invalidation.
    paths = [path for path, _, _ in calls]
    assert paths.count(f"/internal/v1/document-versions/{ver_id}/index/build") == 2
    assert paths.count(f"/internal/v1/document-versions/{ver_id}/grant-invalidation") == 1
    assert paths.count(f"/internal/v1/document-versions/{ver_id}/index/delete") == 1
    assert len(paths) == 4
    build_bodies = [body for path, body, _ in calls if path.endswith("/index/build")]
    assert build_bodies[-1] == {"document_id": str(doc_id), "canonical_sha256": "a" * 64}


def test_events_for_ai_wait_until_ai_is_configured(db_session, core):
    """A worker without AI configured used to mark index events published: lost for good."""
    document_id, version_id = uuid4(), uuid4()
    with db_session() as session:
        record_outbox_event(
            session,
            "document.version.published",
            document_id,
            1,
            {"document_id": document_id, "version_id": version_id, "canonical_sha256": "a" * 64},
        )
        record_outbox_event(
            session, "document.grant.changed", core.class_id, 1, {"document_id": document_id}
        )
        session.commit()

    unconfigured = build_outbox_publisher(Settings(ai_api_url=None), db_session)
    assert relay_outbox_events(db_session, publisher=unconfigured) == 1
    with db_session() as session:
        events = {e.event_type: e for e in session.scalars(select(OutboxEvent))}
        held = events["document.version.published"]
        assert held.published_at is None
        assert held.last_error_code == "OUTBOX_CONSUMER_UNCONFIGURED"
        assert events["document.grant.changed"].published_at is not None
        held.available_at = utc_now() - timedelta(seconds=1)  # backoff elapsed
        session.commit()

    calls = []

    def ai(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(202)

    config = Settings(ai_api_url="http://ai.test", ai_internal_service_secret="ai-secret")
    with httpx.Client(transport=httpx.MockTransport(ai)) as http:
        publisher = build_outbox_publisher(config, db_session, http_client=http)
        assert relay_outbox_events(db_session, publisher=publisher) == 1
    assert calls == [f"/internal/v1/document-versions/{version_id}/index/build"]


def test_internal_locate_caches_projected_page_ranges_and_invalidates_on_sha_change(
    client, core, upload, db_session, storage, monkeypatch
):
    from app.modules.grants.service import clear_locate_cache

    clear_locate_cache()
    up_resp = upload(title="Giải tích 12 Cache")
    assert up_resp.status_code == 201, up_resp.text
    doc = up_resp.json()
    version_id = doc["latest_version"]["id"]
    _store_multipage_canonical(db_session, storage, version_id, file_type="PDF")

    grant_resp = client.post(
        f"{class_documents(core.class_id)}/grants",
        json={"document_id": doc["id"]},
        headers=bearer("primary"),
    )
    assert grant_resp.status_code == 201

    read_calls = 0
    orig_read = storage.read_bytes

    def counting_read(key: str, *, expected_sha256: str | None = None):
        nonlocal read_calls
        if str(key).startswith("canonical/"):
            read_calls += 1
        return orig_read(key, expected_sha256=expected_sha256)

    monkeypatch.setattr(storage, "read_bytes", counting_read)

    page1_len = len("## Chương 1. Mở đầu\n\nTrang đầu giới thiệu tổng quan.")
    p2_heading_len = len("## Bài 2. Định lý chính")
    body_start = page1_len + 2 + p2_heading_len + 2
    payload = {
        "class_id": str(core.class_id),
        "school_id": str(core.school_id),
        "document_version_id": version_id,
        "source_id": version_id,
        "source_spans": [[body_start, body_start + 18]],
    }
    for _ in range(3):
        resp = client.post("/internal/v1/documents/locate", json=payload, headers=INTERNAL_KEY)
        assert resp.status_code == 200
        assert resp.json()["location"]["page"] == 2
    assert read_calls == 1

    # Changing canonical_sha256 invalidates cache entry automatically.
    with db_session() as session:
        ver = session.get(DocumentVersion, UUID(version_id))
        updated_canonical = {
            "schema_version": "idp-canonical-1",
            "pages": [
                {"page_number": 5, "blocks": [{"type": "Text", "text": "Trang năm mới cập nhật nội dung."}]},
            ],
        }
        ver.canonical_sha256 = storage.save_bytes(
            ver.canonical_storage_key, json.dumps(updated_canonical, ensure_ascii=False).encode()
        )
        session.commit()

    resp2 = client.post(
        "/internal/v1/documents/locate",
        json={**payload, "source_spans": [[0, 10]]},
        headers=INTERNAL_KEY,
    )
    assert resp2.status_code == 200
    assert resp2.json()["location"]["page"] == 5
    assert read_calls == 2
