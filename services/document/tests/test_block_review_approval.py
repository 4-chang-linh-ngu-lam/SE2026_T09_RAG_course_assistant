"""ISS-04: owners release held Canonical blocks to the Tutor index (approve-blocks / accept).

Held blocks stay out of the AI projection until the owner approves them; an
approval rewrites the stored Canonical with ``review_approved``, records an
audit event and publishes the version again so the AI index is rebuilt from the
shared projection (``idp/canonical/projection.py``).
"""

import json
from hashlib import sha256
from uuid import UUID

import pytest
from conftest import DOCUMENTS, bearer
from sqlalchemy import select

from app import worker
from app.common.config import Settings
from app.model_registry import AuditEvent, DocumentVersion, OutboxEvent
from app.modules.versions.idp_runner import IdpRunOutcome
from app.modules.versions.projection import canonical_to_markdown

PUBLISHED = "document.version.published"
HELD_TEXT = "Bảng số liệu lượng mưa trung bình các tháng."
FREE_TEXT = "Vòng tuần hoàn của nước gồm bốc hơi, ngưng tụ và mưa."


def _url(document_id, version_id):
    return f"{DOCUMENTS}/{document_id}/versions/{version_id}"


def _canonical():
    return {
        "schema_version": "idp-canonical-2",
        "pages": [{"page_number": 1, "page_id": 1, "blocks": [
            {"block_id": "b-free", "type": "Text", "text": FREE_TEXT, "held": False},
            {"block_id": "b-held", "type": "Text", "text": HELD_TEXT, "held": True,
             "hold_reasons": ["LOW_CONFIDENCE"]},
            {"block_id": "b-gap", "type": "Table", "text": "", "source": "structured_region",
             "review_flags": [{"code": "TABLE_EMPTY"}]},
        ]}],
    }


def _new_version(client, db_session, storage, document_id, status):
    response = client.post(
        f"{DOCUMENTS}/{document_id}/versions",
        files={"file": ("next.txt", b"next", "text/plain")},
        headers=bearer("primary"),
    )
    assert response.status_code == 201, response.text
    version_id = response.json()["id"]
    raw = json.dumps(_canonical(), ensure_ascii=False).encode()
    outcome = IdpRunOutcome(status, canonical_bytes=raw, canonical_schema_version="idp-canonical-2",
                            page_count=1, review_summary={"review_item_count": 1, "flag_codes": [],
                                                          "flagged_pages": [1]}
                            if status == "NEEDS_REVIEW" else None)
    assert worker.process_next_version(db_session, storage, Settings(), runner=lambda *a, **k: outcome)
    return version_id


def _version(db_session, version_id):
    with db_session() as session:
        return session.get(DocumentVersion, UUID(version_id))


def _events(db_session):
    with db_session() as session:
        return list(session.scalars(select(OutboxEvent).where(OutboxEvent.event_type == PUBLISHED)))


def _stored(storage, version):
    return json.loads(storage.read_bytes(version.canonical_storage_key, expected_sha256=version.canonical_sha256))


def test_accept_with_approval_releases_held_blocks_to_the_tutor_projection(
    client, shared, db_session, storage
):
    doc_id = shared["id"]
    version_id = _new_version(client, db_session, storage, doc_id, "NEEDS_REVIEW")
    before = _stored(storage, _version(db_session, version_id))
    assert HELD_TEXT not in canonical_to_markdown(before)[0]
    events_before = len(_events(db_session))

    coverage = client.get(f"{_url(doc_id, version_id)}/tutor-coverage", headers=bearer("primary"))
    assert coverage.status_code == 200, coverage.text
    assert coverage.json()["held_blocks"] == 1
    assert coverage.json()["held_items"][0]["block_id"] == "b-held"

    accepted = client.post(f"{_url(doc_id, version_id)}/accept", headers=bearer("primary"),
                           json={"approve_held_blocks": True})
    assert accepted.status_code == 200, accepted.text
    body = accepted.json()
    assert body["processing_status"] == "SUCCESS"
    assert body["tutor_coverage"]["review_approved_blocks"] == 1
    assert body["tutor_coverage"]["held_blocks"] == 0

    version = _version(db_session, version_id)
    after = _stored(storage, version)
    assert version.canonical_sha256 == sha256(storage.read_bytes(version.canonical_storage_key)).hexdigest()
    held = next(b for b in after["pages"][0]["blocks"] if b["block_id"] == "b-held")
    assert held["review_approved"] is True and held["held"] is True
    assert after["review_approval"]["scope"] == "all_held"
    text = canonical_to_markdown(after)[0]
    assert HELD_TEXT in text and FREE_TEXT in text
    assert "⟦" in text  # the untranscribed table stays a marker: nothing to approve
    events = _events(db_session)
    assert len(events) == events_before + 1
    assert events[-1].payload_json["canonical_sha256"] == version.canonical_sha256


def test_approve_selected_blocks_on_published_version_republishes(client, shared, db_session, storage):
    doc_id = shared["id"]
    version_id = _new_version(client, db_session, storage, doc_id, "SUCCESS")
    events_before = len(_events(db_session))
    response = client.post(f"{_url(doc_id, version_id)}/approve-blocks", headers=bearer("primary"),
                           json={"approved_block_ids": ["b-held"]})
    assert response.status_code == 200, response.text
    assert response.json()["tutor_coverage"]["review_approved_blocks"] == 1
    assert len(_events(db_session)) == events_before + 1
    with db_session() as session:
        audit = session.scalars(
            select(AuditEvent).where(AuditEvent.action == "DOCUMENT_VERSION_BLOCKS_APPROVED")
        ).one()
        assert audit.target_id == UUID(version_id)
    # Approving again changes nothing and publishes nothing.
    again = client.post(f"{_url(doc_id, version_id)}/approve-blocks", headers=bearer("primary"),
                        json={"approved_block_ids": ["b-held"]})
    assert again.status_code == 200
    assert len(_events(db_session)) == events_before + 1


@pytest.mark.parametrize("payload", [
    {},
    {"approved_block_ids": []},
    {"approved_block_ids": ["b-free"]},  # not held
    {"approved_block_ids": ["b-gap"]},  # no readable text to approve
    {"approved_block_ids": ["missing"]},
])
def test_approve_blocks_rejects_invalid_selection(payload, client, shared, db_session, storage):
    doc_id = shared["id"]
    version_id = _new_version(client, db_session, storage, doc_id, "SUCCESS")
    sha_before = _version(db_session, version_id).canonical_sha256
    response = client.post(f"{_url(doc_id, version_id)}/approve-blocks", headers=bearer("primary"),
                           json=payload)
    assert response.status_code == 422, response.text
    assert _version(db_session, version_id).canonical_sha256 == sha_before


def test_only_the_owner_can_approve_or_read_coverage(client, shared, db_session, storage):
    doc_id = shared["id"]
    version_id = _new_version(client, db_session, storage, doc_id, "SUCCESS")
    for role in ("assisting", "student"):  # co-teacher of the class, student
        approve = client.post(f"{_url(doc_id, version_id)}/approve-blocks", headers=bearer(role),
                              json={"approve_held_blocks": True})
        coverage = client.get(f"{_url(doc_id, version_id)}/tutor-coverage", headers=bearer(role))
        assert approve.status_code in {403, 404}, (role, approve.text)
        assert coverage.status_code in {403, 404}, (role, coverage.text)
    assert "review_approval" not in _stored(storage, _version(db_session, version_id))


def test_approve_blocks_uses_new_key_and_cleans_up_on_commit_rollback(
    monkeypatch, db_session, shared, storage, client, core
):
    doc_id = shared["id"]
    version_id = _new_version(client, db_session, storage, doc_id, "SUCCESS")
    before = _version(db_session, version_id)
    old_key = before.canonical_storage_key
    old_sha = before.canonical_sha256

    from uuid import uuid4

    from app.modules.versions.service import approve_version_blocks

    actor = core.users["primary"]

    saved_keys: list[str] = []
    orig_save = storage.save_bytes

    def tracking_save(key: str, data: bytes, *, expected_sha256: str | None = None) -> str:
        saved_keys.append(key)
        return orig_save(key, data, expected_sha256=expected_sha256)

    monkeypatch.setattr(storage, "save_bytes", tracking_save)

    def boom_flush():
        raise RuntimeError("simulated_commit_failure")

    # Test rollback safety: save succeeds to a new key, then DB fails before commit.
    with db_session() as session:
        monkeypatch.setattr(session, "flush", boom_flush)
        with pytest.raises(RuntimeError, match="simulated_commit_failure"):
            approve_version_blocks(
                session,
                storage,
                actor,
                UUID(doc_id),
                UUID(version_id),
                uuid4(),
                approved_block_ids=["b-held"],
            )

    assert len(saved_keys) == 1
    assert saved_keys[0] != old_key
    assert not storage.exists(saved_keys[0])
    after_fail = _version(db_session, version_id)
    assert after_fail.canonical_storage_key == old_key
    assert after_fail.canonical_sha256 == old_sha
    assert storage.read_bytes(old_key, expected_sha256=old_sha)

    # Normal approval writes to a new immutable storage key (does not overwrite old key).
    ok = client.post(
        f"{_url(doc_id, version_id)}/approve-blocks",
        headers=bearer("primary"),
        json={"approved_block_ids": ["b-held"]},
    )
    assert ok.status_code == 200
    after_ok = _version(db_session, version_id)
    assert after_ok.canonical_storage_key != old_key
    assert after_ok.canonical_sha256 != old_sha
    assert storage.exists(old_key)
    assert storage.read_bytes(after_ok.canonical_storage_key, expected_sha256=after_ok.canonical_sha256)
