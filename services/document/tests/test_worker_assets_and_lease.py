"""Worker: asset key normalization, attempt-scoped Canonical keys, lease heartbeat."""

from __future__ import annotations

import json
import time
from uuid import UUID

from app import worker
from app.common.config import Settings
from app.common.db import transaction
from app.model_registry import DocumentVersion
from app.modules.versions import processing
from app.modules.versions.figures import storage_asset_path
from app.modules.versions.idp_runner import IdpRunOutcome


def _outcome(out_dir, asset_name: str) -> IdpRunOutcome:
    media = out_dir / "assets" / "media"
    media.mkdir(parents=True)
    (media / asset_name).write_bytes(b"\x89PNG fake")
    canonical = {
        "schema_version": "idp-canonical-2",
        "pages": [{"page_id": 1, "blocks": [{"type": "Text", "text": "Bài học"}]}],
    }
    return IdpRunOutcome(
        "SUCCESS",
        canonical_bytes=json.dumps(canonical).encode(),
        canonical_schema_version="idp-canonical-2",
        page_count=1,
    )


def test_storage_asset_path_keeps_valid_names_and_normalizes_the_rest():
    assert storage_asset_path("media/image1.png") == "media/image1.png"
    safe = storage_asset_path("media/ảnh minh họa 1.PNG")
    assert safe.startswith("media/anh_minh_hoa_1-") and safe.endswith(".png")
    assert safe == storage_asset_path("media/ảnh minh họa 1.PNG")
    assert storage_asset_path("media/a b.png") != storage_asset_path("media/a_b.png")
    assert storage_asset_path("CON.png") != "CON.png"


def test_vietnamese_asset_name_no_longer_fails_the_version(upload, db_session, storage):
    doc = upload().json()
    version_id = doc["latest_version"]["id"]

    def runner(source_path, out_dir, **kwargs):
        return _outcome(out_dir, "ảnh minh họa 1.png")

    assert worker.process_next_version(db_session, storage, Settings(), runner=runner)
    with db_session() as session:
        version = session.get(DocumentVersion, UUID(version_id))
        assert version.processing_status == "SUCCESS", version.error_code
        key = f"canonical/{doc['id']}/{version_id}/assets/" + storage_asset_path(
            "media/ảnh minh họa 1.png"
        )
    assert storage.read_bytes(key) == b"\x89PNG fake"


def test_canonical_key_is_attempt_scoped_after_the_first_attempt():
    lease = processing.VersionLease(
        UUID(int=1), UUID(int=2), 1, "PDF", "src", "0" * 64, 1
    )
    assert processing._canonical_key(lease).endswith(f"/{UUID(int=1)}.json")
    retry = processing.VersionLease(UUID(int=1), UUID(int=2), 3, "PDF", "src", "0" * 64, 1)
    assert processing._canonical_key(retry).endswith(f"/{UUID(int=1)}.attempt3.json")


def test_lease_is_renewed_while_the_reader_runs(upload, db_session, storage):
    doc = upload().json()
    version_id = UUID(doc["latest_version"]["id"])
    config = Settings(document_worker_lease_seconds=3)
    seen: list = []

    def slow_runner(source_path, out_dir, **kwargs):
        with db_session() as session:
            start = session.get(DocumentVersion, version_id).available_at
        time.sleep(2.5)
        with db_session() as session:
            seen.append((start, session.get(DocumentVersion, version_id).available_at))
        return _outcome(out_dir, "image1.png")

    assert worker.process_next_version(db_session, storage, config, runner=slow_runner)
    start, later = seen[0]
    assert later > start
    with db_session() as session, transaction(session):
        assert session.get(DocumentVersion, version_id).processing_status == "SUCCESS"
