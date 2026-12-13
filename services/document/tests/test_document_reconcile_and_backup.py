"""Phase 4 tests: Document isolated reconciler, backup/restore, /metrics.prom, boundaries, DB roles."""

from __future__ import annotations

import ast
import hashlib
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.common.audit import AuditEvent
from app.common.config import get_settings
from app.common.db import get_db
from app.common.outbox import OutboxEvent
from app.common.s3_storage import S3VolumeStorage
from app.common.storage import LocalVolumeStorage
from app.main import create_app
from app.model_registry import Base
from app.modules.grants.models import ClassDocumentGrant
from app.modules.library.models import Document
from app.modules.versions.models import DocumentVersion
from app.modules.versions.reconcile import DocumentArtifactReconciler
from ops.backup import DocumentBackupService

DOCUMENT_ROOT = Path(__file__).resolve().parents[1]


class _FakeS3Error(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class _Body:
    def __init__(self, data: bytes):
        self._data = data
        self._pos = 0

    def read(self, size: int = -1) -> bytes:
        if size is None or size < 0:
            size = len(self._data) - self._pos
        start = self._pos
        self._pos = min(len(self._data), self._pos + size)
        return self._data[start:self._pos]


class _FakeS3:
    def __init__(self):
        self.objects: dict[tuple[str, str], tuple[bytes, dict[str, str], datetime]] = {}
        self.uploads: dict[str, tuple[dict, list[tuple[int, bytes]]]] = {}
        self.now = datetime.now(UTC)

    def head_object(self, *, Bucket: str, Key: str):
        val = self.objects.get((Bucket, Key))
        if val is None:
            raise _FakeS3Error("404")
        return {"ContentLength": len(val[0]), "Metadata": val[1], "LastModified": val[2]}

    def put_object(self, **req):
        self.objects[(req["Bucket"], req["Key"])] = (
            req["Body"],
            dict(req.get("Metadata", {})),
            self.now,
        )

    def get_object(self, *, Bucket: str, Key: str):
        val = self.objects.get((Bucket, Key))
        if val is None:
            raise _FakeS3Error("NoSuchKey")
        return {"Body": _Body(val[0])}

    def delete_object(self, *, Bucket: str, Key: str):
        self.objects.pop((Bucket, Key), None)

    def list_objects_v2(self, *, Bucket: str, Prefix: str = "", ContinuationToken=None):
        contents = [
            {"Key": key, "Size": len(val[0]), "LastModified": val[2]}
            for (bucket, key), val in sorted(self.objects.items())
            if bucket == Bucket and key.startswith(Prefix)
        ]
        return {"Contents": contents, "IsTruncated": False}

    def create_multipart_upload(self, **req):
        uid = uuid4().hex
        self.uploads[uid] = (req, [])
        return {"UploadId": uid}

    def upload_part(self, **req):
        self.uploads[req["UploadId"]][1].append((req["PartNumber"], req["Body"]))
        return {"ETag": hashlib.md5(req["Body"]).hexdigest()}

    def complete_multipart_upload(self, **req):
        meta, parts = self.uploads.pop(req["UploadId"])
        data = b"".join(b for _, b in sorted(parts))
        self.objects[(req["Bucket"], req["Key"])] = (
            data,
            dict(meta.get("Metadata", {})),
            self.now,
        )


def _sqlite_session_factory(db_path: Path):
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        execution_options={"schema_translate_map": {"document": None}},
    )

    @event.listens_for(engine, "connect")
    def _fk(conn, _rec):
        conn.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    return engine, sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def _seed_doc(session_factory, storage):
    school_id, owner_id, doc_id, ver_id = uuid4(), uuid4(), uuid4(), uuid4()
    raw_bytes = b"%PDF-1.4\nsample"
    canon_bytes = b'{"pages":[{"page_number":1,"blocks":[]}]}'
    raw_sha = storage.save_bytes(f"raw/{doc_id}/{ver_id}.pdf", raw_bytes)
    canon_sha = hashlib.sha256(canon_bytes).hexdigest()
    storage.save_bytes(f"canonical/{doc_id}/{ver_id}.json", canon_bytes, expected_sha256=canon_sha)

    with session_factory() as session:
        session.add(
            Document(
                id=doc_id,
                school_id=school_id,
                owner_user_id=owner_id,
                title="Algebra",
                format="PDF",
            )
        )
        session.flush()
        session.add(
            DocumentVersion(
                id=ver_id,
                document_id=doc_id,
                version_number=1,
                original_filename="algebra.pdf",
                file_type="PDF",
                mime_type="application/pdf",
                file_size_bytes=len(raw_bytes),
                source_sha256=raw_sha,
                storage_key=f"raw/{doc_id}/{ver_id}.pdf",
                canonical_storage_key=f"canonical/{doc_id}/{ver_id}.json",
                canonical_sha256=canon_sha,
                processing_status="SUCCESS",
            )
        )
        session.add(
            ClassDocumentGrant(
                id=uuid4(),
                school_id=school_id,
                class_id=uuid4(),
                document_id=doc_id,
                granted_by_user_id=owner_id,
                is_active=True,
            )
        )
        session.add(
            OutboxEvent(
                id=uuid4(),
                schema_version=1,
                event_type="document.version.published",
                aggregate_id=doc_id,
                aggregate_version=1,
                payload_json={"document_id": str(doc_id)},
            )
        )
        session.add(
            AuditEvent(
                id=uuid4(),
                school_id=school_id,
                actor_id=owner_id,
                action="DOCUMENT_UPLOADED",
                target_type="DOCUMENT",
                target_id=doc_id,
                correlation_id=uuid4(),
                metadata_json={"version_number": 1},
            )
        )
        session.commit()
    return doc_id, ver_id


def test_document_reconciler_s3_and_local_grace_dry_run_and_missing(tmp_path):
    engine, session_factory = _sqlite_session_factory(tmp_path / "doc.sqlite")
    try:
        fake = _FakeS3()
        storage = S3VolumeStorage("lumi-documents", client=fake)
        doc_id, ver_id = _seed_doc(session_factory, storage)

        # Deleted document leaves unreferenced objects + an in-flight PENDING doc stays protected.
        old_time = datetime.now(UTC) - timedelta(hours=30)
        fake.now = old_time
        del_doc, del_ver = uuid4(), uuid4()
        pend_doc, pend_ver = uuid4(), uuid4()
        del_key = f"raw/{del_doc}/{del_ver}.pdf"
        pend_key = f"raw/{pend_doc}/{pend_ver}.pdf"
        del_sha = storage.save_bytes(del_key, b"deleted-doc")
        pend_sha = storage.save_bytes(pend_key, b"pending-upload")
        fake.now = datetime.now(UTC)

        with session_factory() as session:
            session.add_all(
                [
                    Document(
                        id=del_doc,
                        school_id=uuid4(),
                        owner_user_id=uuid4(),
                        title="Deleted",
                        format="PDF",
                        deleted_at=old_time,
                    ),
                    Document(
                        id=pend_doc,
                        school_id=uuid4(),
                        owner_user_id=uuid4(),
                        title="Uploading",
                        format="PDF",
                        deleted_at=old_time,
                    ),
                ]
            )
            session.flush()
            session.add_all(
                [
                    DocumentVersion(
                        id=del_ver,
                        document_id=del_doc,
                        version_number=1,
                        original_filename="d.pdf",
                        file_type="PDF",
                        mime_type="application/pdf",
                        file_size_bytes=11,
                        source_sha256=del_sha,
                        storage_key=del_key,
                        processing_status="SUCCESS",
                    ),
                    DocumentVersion(
                        id=pend_ver,
                        document_id=pend_doc,
                        version_number=1,
                        original_filename="p.pdf",
                        file_type="PDF",
                        mime_type="application/pdf",
                        file_size_bytes=14,
                        source_sha256=pend_sha,
                        storage_key=pend_key,
                        processing_status="PENDING",
                    ),
                ]
            )
            session.commit()

        clock = [fake.now.timestamp()]
        seen: dict[str, float] = {}
        reconciler = DocumentArtifactReconciler(
            session_factory, storage, grace_seconds=86400.0, now_fn=lambda: clock[0]
        )

        # Pass 1 dry-run default deletes nothing; PENDING doc never marked orphan.
        p1 = reconciler.reconcile(seen_orphans=seen)
        assert p1["dry_run"] is True
        assert del_key in p1["orphan_keys"]
        assert pend_key not in p1["orphan_keys"]
        assert p1["deleted_keys"] == []

        # Pass 2 after 24h with apply deletes orphan only.
        clock[0] += 90000.0
        p2 = reconciler.reconcile(dry_run=False, seen_orphans=seen)
        assert p2["deleted_keys"] == [del_key]
        assert storage.exists(del_key) is False
        assert storage.exists(f"raw/{doc_id}/{ver_id}.pdf") is True
        assert storage.exists(pend_key) is True

        # Missing referenced artifact is detected.
        storage.delete(f"canonical/{doc_id}/{ver_id}.json")
        scan = reconciler.scan()
        assert f"canonical/{doc_id}/{ver_id}.json" in scan["missing_artifacts"]

        # LocalVolumeStorage enumeration also works.
        local = LocalVolumeStorage(tmp_path / "local_vol")
        local.save_bytes("orphan/extra.bin", b"extra")
        local_rec = DocumentArtifactReconciler(
            session_factory, local, grace_seconds=0.0, now_fn=lambda: clock[0]
        )
        assert [o["key"] for o in local_rec.scan()["orphan_items"]] == ["orphan/extra.bin"]
    finally:
        engine.dispose()


def test_document_backup_verify_and_restore_drill(tmp_path):
    src_engine, src_sf = _sqlite_session_factory(tmp_path / "src.sqlite")
    dst_engine, dst_sf = _sqlite_session_factory(tmp_path / "dst.sqlite")
    try:
        src_storage = S3VolumeStorage("lumi-documents", client=_FakeS3())
        dst_storage = S3VolumeStorage("lumi-documents", client=_FakeS3())
        doc_id, ver_id = _seed_doc(src_sf, src_storage)

        svc = DocumentBackupService(src_sf, src_storage)
        manifest = svc.create_backup(tmp_path / "backups")
        assert manifest["contains_secrets"] is False
        backup_dir = tmp_path / "backups" / manifest["backup_id"]
        assert DocumentBackupService.verify_backup(backup_dir)["backup_id"] == manifest["backup_id"]

        # Tamper detection.
        target_obj = backup_dir / f"objects/raw/{doc_id}/{ver_id}.pdf"
        original_bytes = target_obj.read_bytes()
        target_obj.write_bytes(b"corrupted")
        with pytest.raises(ValueError, match="checksum mismatch"):
            DocumentBackupService.verify_backup(backup_dir)
        target_obj.write_bytes(original_bytes)

        with pytest.raises(ValueError, match="confirm_backup_id"):
            DocumentBackupService.restore_backup(
                backup_dir, dst_sf, dst_storage, confirm_backup_id=str(uuid4())
            )

        restored = DocumentBackupService.restore_backup(
            backup_dir, dst_sf, dst_storage, confirm_backup_id=manifest["backup_id"]
        )
        assert restored["restored_objects"] == 2
        assert restored["restored_tables"]["documents"] == 1
        assert dst_storage.exists(f"raw/{doc_id}/{ver_id}.pdf")
        assert dst_storage.exists(f"canonical/{doc_id}/{ver_id}.json")
        with dst_sf() as session:
            assert session.scalar(select(Document)).id == doc_id
    finally:
        src_engine.dispose()
        dst_engine.dispose()


def test_document_metrics_prom_auth_and_zero_pii(tmp_path, monkeypatch):
    engine, sf = _sqlite_session_factory(tmp_path / "metrics.sqlite")
    try:
        storage = LocalVolumeStorage(tmp_path / "vol")
        doc_id, _ = _seed_doc(sf, storage)

        monkeypatch.setenv("INTERNAL_SERVICE_SECRET", "doc-metrics-secret")
        get_settings.cache_clear()
        app = create_app()

        def _override_db():
            with sf() as session:
                yield session

        app.dependency_overrides[get_db] = _override_db
        with TestClient(app) as client:
            assert client.get("/metrics.prom").status_code == 401
            assert client.get("/metrics.prom", headers={"X-Service-Key": "wrong"}).status_code == 401
            resp = client.get("/metrics.prom", headers={"X-Service-Key": "doc-metrics-secret"})
            assert resp.status_code == 200
            assert 'document_versions_by_status{status="SUCCESS"} 1' in resp.text
            assert "document_outbox_pending 1" in resp.text
            assert str(doc_id) not in resp.text
            assert "Algebra" not in resp.text
    finally:
        get_settings.cache_clear()
        engine.dispose()


def test_document_isolation_boundaries_and_db_init_script():
    for rel in (
        "app/common/s3_storage.py",
        "app/modules/versions/reconcile.py",
        "ops/backup.py",
    ):
        tree = ast.parse((DOCUMENT_ROOT / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(("rag", "services.rag", "services.ai"))
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(("rag", "services.rag", "services.ai"))

    raw = (DOCUMENT_ROOT / "docker" / "init-document-db.sh").read_bytes()
    assert b"\r" not in raw
    text = raw.decode("utf-8")
    assert "REVOKE CREATE ON SCHEMA document FROM %I" in text
    assert "REVOKE UPDATE, DELETE ON TABLE document.audit_events FROM %I" in text
    assert "DOCUMENT_DB_RUNTIME_USER" in text
