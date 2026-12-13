from __future__ import annotations

import pytest

from services.rag.ingestion.backup import SystemBackupService
from services.rag.storage.s3 import S3Storage
from services.rag.tests.test_data_artifact_store import FakeS3


def test_system_backup_round_trip_uses_separate_bucket_and_checksums(tmp_path):
    source = S3Storage("source", client=FakeS3())
    backup = S3Storage("backup", client=FakeS3())
    target = S3Storage("restored", client=FakeS3())
    source.put_bytes("documents/doc/raw/source.md", b"source")
    source.put_bytes("ai/corpora/generation/manifest.json", b"{}")
    source.put_bytes("uploads/tenant/input.md", b"not an immutable artifact")
    document_dump = tmp_path / "document_data.dump"
    rag_dump = tmp_path / "rag_data.dump"
    document_dump.write_bytes(b"document dump")
    rag_dump.write_bytes(b"rag dump")
    service = SystemBackupService(source, backup)

    manifest = service.create({"document_data": document_dump, "rag_data": rag_dump})
    restored = service.restore_objects(manifest["backup_id"], target)
    paths = service.download_databases(manifest["backup_id"], tmp_path / "restore")

    assert restored == {"objects": 2, "bytes": 8}
    assert target.read_bytes("documents/doc/raw/source.md") == b"source"
    assert target.read_bytes("ai/corpora/generation/manifest.json") == b"{}"
    assert paths["document_data"].read_bytes() == b"document dump"
    assert paths["rag_data"].read_bytes() == b"rag dump"
    assert target.list("uploads/") == []


def test_storage_rejects_path_traversal():
    source = S3Storage("source", client=FakeS3())
    with pytest.raises(ValueError, match="unsafe object key"):
        source.open("../secret")


def test_storage_empty_capabilities_fail_closed():
    storage = S3Storage("source", client=FakeS3(), capabilities=set())
    with pytest.raises(PermissionError):
        storage.head("documents/source.md")
    with pytest.raises(PermissionError):
        storage.put_bytes("documents/source.md", b"content")
    with pytest.raises(PermissionError):
        storage.list("documents/")
    with pytest.raises(PermissionError):
        storage.delete("documents/source.md")


def test_restore_storage_uses_restore_endpoint(monkeypatch):
    from services.rag.ingestion.backup_cli import _storage

    calls = {}
    client = FakeS3()
    monkeypatch.setenv("RESTORE_S3_ENDPOINT_URL", "http://restore-storage:9000")
    def fake_client(*args, **kwargs):
        calls["options"] = kwargs
        return client

    monkeypatch.setattr("boto3.client", fake_client)
    storage = _storage("restore-bucket", restore=True)
    assert storage.client is client
    assert calls["options"]["endpoint_url"] == "http://restore-storage:9000"
