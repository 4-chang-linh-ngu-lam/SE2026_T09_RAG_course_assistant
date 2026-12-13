from __future__ import annotations

import hashlib
import io
import os
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from app.common.config import Settings
from app.common.outbox import OutboxEvent
from app.common.s3_storage import S3VolumeStorage
from app.common.storage import StorageIntegrityError
from app.worker import build_outbox_publisher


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
        self.objects: dict[tuple[str, str], tuple[bytes, dict[str, str]]] = {}
        self.uploads: dict[str, tuple[dict, list[tuple[int, bytes]]]] = {}

    def head_object(self, *, Bucket: str, Key: str):
        val = self.objects.get((Bucket, Key))
        if val is None:
            raise _FakeS3Error("404")
        return {"ContentLength": len(val[0]), "Metadata": val[1]}

    def put_object(self, **req):
        self.objects[(req["Bucket"], req["Key"])] = (req["Body"], dict(req["Metadata"]))

    def get_object(self, *, Bucket: str, Key: str):
        val = self.objects.get((Bucket, Key))
        if val is None:
            raise _FakeS3Error("NoSuchKey")
        return {"Body": _Body(val[0])}

    def delete_object(self, *, Bucket: str, Key: str):
        self.objects.pop((Bucket, Key), None)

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
        self.objects[(req["Bucket"], req["Key"])] = (data, dict(meta["Metadata"]))

    def abort_multipart_upload(self, **req):
        self.uploads.pop(req["UploadId"], None)


def test_s3_volume_storage_implements_storage_backend_contract():
    client = _FakeS3()
    storage = S3VolumeStorage("lumi-documents", client=client, server_side_encryption="AES256")
    assert storage.check_ready() is True

    data = b"hello-canonical-document"
    sha = hashlib.sha256(data).hexdigest()
    assert storage.save_bytes("source/doc1/ver1", data, expected_sha256=sha) == sha
    assert storage.exists("source/doc1/ver1") is True
    assert storage.read_bytes("source/doc1/ver1", expected_sha256=sha) == data

    with pytest.raises(StorageIntegrityError):
        storage.save_bytes("source/doc1/ver2", data, expected_sha256="0" * 64)
    with pytest.raises(StorageIntegrityError):
        storage.read_bytes("source/doc1/ver1", expected_sha256="0" * 64)

    big = os.urandom(5 * 1024 * 1024 + 99)
    big_sha = hashlib.sha256(big).hexdigest()
    assert storage.save_file("source/doc1/big.pdf", io.BytesIO(big), expected_sha256=big_sha) == big_sha
    assert storage.read_bytes("source/doc1/big.pdf", expected_sha256=big_sha) == big

    storage.delete("source/doc1/ver1")
    assert storage.exists("source/doc1/ver1") is False

    for bad in ("../escape", "/abs/path", "CON/file", "a\\b"):
        with pytest.raises(ValueError):
            storage.exists(bad)


def test_outbox_publisher_routes_document_deleted_to_index_delete(monkeypatch):
    doc_id = uuid4()
    ver_id = uuid4()
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(204)

    monkeypatch.setattr("app.worker.list_success_version_ids", lambda _session, _doc: [ver_id])

    class _DummySessionCtx:
        def __enter__(self):
            return SimpleNamespace()

        def __exit__(self, *_args):
            return False

    config = Settings(
        ai_api_url="http://ai:8001",
        ai_internal_service_secret="internal-test-secret",
    )
    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    publisher = build_outbox_publisher(config, _DummySessionCtx, http_client=http_client)

    publisher(
        OutboxEvent(
            id=uuid4(),
            schema_version=1,
            event_type="document.deleted",
            aggregate_id=doc_id,
            aggregate_version=1,
            payload_json={"document_id": str(doc_id)},
        )
    )
    publisher(
        OutboxEvent(
            id=uuid4(),
            schema_version=1,
            event_type="document.grant.changed",
            aggregate_id=uuid4(),
            aggregate_version=1,
            payload_json={"document_id": str(doc_id), "is_active": False},
        )
    )

    assert calls == [
        f"/internal/v1/document-versions/{ver_id}/index/delete",
        f"/internal/v1/document-versions/{ver_id}/grant-invalidation",
    ]
