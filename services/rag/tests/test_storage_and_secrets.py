from __future__ import annotations

import hashlib
import io
import os
import uuid
from types import SimpleNamespace

import pytest

from rag.storage.bootstrap import bootstrap_buckets
from rag.storage.bootstrap import main as bootstrap_main
from rag.storage.s3 import S3Storage, StorageConflictError, StorageError
from rag.worker.secret_loader import require_non_default_secret, runtime_secret


class FakeS3Error(Exception):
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

    def close(self) -> None:
        return None


class FakeS3:
    def __init__(self):
        self.buckets: set[str] = set()
        self.objects: dict[tuple[str, str], tuple[bytes, dict[str, str], str | None]] = {}
        self.put_requests: list[dict] = []
        self.multipart_requests: list[dict] = []
        self.multipart_uploads: dict[str, dict] = {}
        self.multipart_parts: dict[str, list[tuple[int, bytes]]] = {}

    def head_bucket(self, *, Bucket: str):
        if Bucket not in self.buckets:
            raise FakeS3Error("404")
        return {}

    def create_bucket(self, *, Bucket: str):
        self.buckets.add(Bucket)
        return {}

    def head_object(self, *, Bucket: str, Key: str):
        value = self.objects.get((Bucket, Key))
        if value is None:
            raise FakeS3Error("404")
        data, metadata, _sse = value
        return {"ContentLength": len(data), "Metadata": metadata}

    def put_object(self, **request):
        key = (request["Bucket"], request["Key"])
        if key in self.objects:
            raise FakeS3Error("412")
        self.buckets.add(request["Bucket"])
        data = request["Body"]
        self.objects[key] = (
            data,
            dict(request["Metadata"]),
            request.get("ServerSideEncryption"),
        )
        self.put_requests.append(request)

    def get_object(self, *, Bucket: str, Key: str):
        if (Bucket, Key) not in self.objects:
            raise FakeS3Error("NoSuchKey")
        return {"Body": _Body(self.objects[(Bucket, Key)][0])}

    def delete_object(self, *, Bucket: str, Key: str):
        self.objects.pop((Bucket, Key), None)

    def list_objects_v2(self, *, Bucket: str, Prefix: str = "", ContinuationToken: str | None = None):
        keys = [
            {"Key": key, "Size": len(data)}
            for (bucket, key), (data, _meta, _sse) in sorted(self.objects.items())
            if bucket == Bucket and key.startswith(Prefix)
        ]
        if len(keys) <= 1:
            return {"Contents": keys, "IsTruncated": False}
        if ContinuationToken is None:
            return {
                "Contents": keys[:1],
                "IsTruncated": True,
                "NextContinuationToken": "page-2",
            }
        return {"Contents": keys[1:], "IsTruncated": False}

    def create_multipart_upload(self, **request):
        upload_id = uuid.uuid4().hex
        self.multipart_uploads[upload_id] = request
        self.multipart_parts[upload_id] = []
        self.multipart_requests.append(request)
        return {"UploadId": upload_id}

    def upload_part(self, **request):
        self.multipart_parts[request["UploadId"]].append(
            (request["PartNumber"], request["Body"])
        )
        return {"ETag": hashlib.md5(request["Body"]).hexdigest()}

    def complete_multipart_upload(self, **request):
        upload_id = request["UploadId"]
        req = self.multipart_uploads.pop(upload_id)
        parts = self.multipart_parts.pop(upload_id)
        data = b"".join(payload for _, payload in sorted(parts))
        self.buckets.add(request["Bucket"])
        self.objects[(request["Bucket"], request["Key"])] = (
            data,
            dict(req["Metadata"]),
            req.get("ServerSideEncryption"),
        )

    def abort_multipart_upload(self, **request):
        upload_id = request["UploadId"]
        self.multipart_uploads.pop(upload_id, None)
        self.multipart_parts.pop(upload_id, None)


def test_runtime_secret_reads_env_and_file_precedence(monkeypatch, tmp_path):
    monkeypatch.setenv("TEST_S3_KEY", "  env-secret  ")
    assert runtime_secret("TEST_S3_KEY") == "env-secret"

    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("  file-secret\n", encoding="utf-8")
    monkeypatch.setenv("TEST_S3_KEY_FILE", str(secret_file))
    assert runtime_secret("TEST_S3_KEY") == "file-secret"

    secret_file.write_text("   \n", encoding="utf-8")
    assert runtime_secret("TEST_S3_KEY", default="fallback-val") == "fallback-val"


def test_require_non_default_secret_fails_closed(monkeypatch):
    monkeypatch.delenv("PROD_SECRET", raising=False)
    monkeypatch.delenv("PROD_SECRET_FILE", raising=False)
    with pytest.raises(ValueError, match="missing required secret"):
        require_non_default_secret("PROD_SECRET", allow_local_default=False, default="change-me-local")

    assert (
        require_non_default_secret(
            "PROD_SECRET", allow_local_default=True, default="change-me-local"
        )
        == "change-me-local"
    )

    placeholder = "change-me-ai-rustfs-local-only"
    monkeypatch.setenv("PROD_SECRET", placeholder)
    with pytest.raises(ValueError, match="forbidden outside local_dev") as exc_info:
        require_non_default_secret("PROD_SECRET", allow_local_default=False)
    assert placeholder not in str(exc_info.value)


def test_s3_storage_create_bucket_put_read_and_invalid_keys():
    client = FakeS3()
    storage = S3Storage("lumi-documents", client=client)

    storage.create_bucket()
    storage.create_bucket()
    assert "lumi-documents" in client.buckets

    payload = b"canonical-doc-bytes"
    first = storage.put_bytes("source/doc-1/ver-1", payload, content_type="application/pdf")
    second = storage.put_bytes("source/doc-1/ver-1", payload)
    assert first == second
    assert first.sha256 == hashlib.sha256(payload).hexdigest()
    assert storage.read_bytes("source/doc-1/ver-1", expected_sha256=first.sha256) == payload

    with pytest.raises(StorageConflictError):
        storage.put_bytes("source/doc-1/ver-1", b"tampered")
    with pytest.raises(StorageError, match="checksum mismatch"):
        storage.read_bytes("source/doc-1/ver-1", expected_sha256="0" * 64)

    for bad_key in ("../escape", "/leading/slash", "win\\slash", ""):
        with pytest.raises(ValueError):
            storage.head(bad_key)


def test_s3_storage_multipart_stream_and_abort():
    client = FakeS3()
    storage = S3Storage("lumi-ai-index", client=client)
    payload = os.urandom(5 * 1024 * 1024 + 123)

    stored = storage.put_stream("ai/corpora/g1/vectors.npy", io.BytesIO(payload))
    assert stored.size == len(payload)
    assert stored.sha256 == hashlib.sha256(payload).hexdigest()
    assert storage.put_stream("ai/corpora/g1/vectors.npy", io.BytesIO(payload)) == stored

    with pytest.raises(StorageConflictError):
        storage.put_stream("ai/corpora/g1/vectors.npy", io.BytesIO(payload + b"z"))

    client2 = FakeS3()
    storage2 = S3Storage("lumi-ai-index", client=client2)
    with pytest.raises(ValueError, match="upload limit"):
        storage2.put_stream(
            "ai/corpora/g1/too-big.bin",
            io.BytesIO(os.urandom(5 * 1024 * 1024 + 1)),
            max_bytes=5 * 1024 * 1024,
        )
    assert client2.multipart_uploads == {}
    assert client2.objects == {}


def test_s3_storage_prefix_capabilities_sse_and_pagination():
    client = FakeS3()
    scoped = S3Storage(
        "lumi-ai-index",
        client=client,
        key_prefix="ai/corpora",
        capabilities={"read", "write", "list"},
        server_side_encryption="aws:kms",
        sse_kms_key_id="arn:aws:kms:ap-southeast-1:111122223333:key/abc",
    )
    scoped.put_bytes("ai/corpora/a.json", b"{}")
    scoped.put_bytes("ai/corpora/b.json", b"{}")

    assert client.put_requests[-1]["ServerSideEncryption"] == "aws:kms"
    assert client.put_requests[-1]["SSEKMSKeyId"].endswith("/abc")
    assert [item["Key"] for item in scoped.list("ai/corpora")] == [
        "ai/corpora/a.json",
        "ai/corpora/b.json",
    ]

    with pytest.raises(PermissionError, match="outside its assigned prefix"):
        scoped.put_bytes("documents/other.json", b"{}")
    with pytest.raises(PermissionError, match="lacks delete capability"):
        scoped.delete("ai/corpora/a.json")

    readonly = S3Storage("lumi-ai-index", client=client, read_only=True)
    with pytest.raises(PermissionError, match="read-only"):
        readonly.put_bytes("ai/corpora/c.json", b"{}")

    bad_client = SimpleNamespace(
        list_objects_v2=lambda **_kwargs: {"Contents": [], "IsTruncated": True}
    )
    with pytest.raises(StorageError, match="continuation token"):
        S3Storage("lumi-ai-index", client=bad_client).list()


def test_bootstrap_buckets_creates_service_scoped_buckets_with_retry(monkeypatch):
    attempts = {"count": 0}
    created: list[str] = []

    class FlakyStore:
        def __init__(self, bucket: str):
            self.bucket = bucket

        def create_bucket(self) -> None:
            attempts["count"] += 1
            if attempts["count"] < 3:
                raise ConnectionError("rustfs starting")
            created.append(self.bucket)

    result = bootstrap_buckets(
        ["lumi-documents", "lumi-documents-backup", "lumi-documents"],
        storage_factory=FlakyStore,
        max_attempts=5,
        retry_sleep_seconds=0.0,
    )
    assert result == ["lumi-documents", "lumi-documents-backup", "lumi-documents"]
    assert created == ["lumi-documents", "lumi-documents-backup", "lumi-documents"]

    created_main: list[str] = []

    class FakeBootstrapStorage:
        def __init__(self, bucket: str, **_kwargs):
            self.bucket = bucket

        def create_bucket(self) -> None:
            created_main.append(self.bucket)

    monkeypatch.setattr("rag.storage.bootstrap.S3Storage", FakeBootstrapStorage)
    monkeypatch.setenv("S3_ENDPOINT_URL", "http://rustfs-ai:9000")
    monkeypatch.setenv("S3_ACCESS_KEY", "ai-rustfs-local")
    monkeypatch.setenv("S3_SECRET_KEY", "secret-val")
    monkeypatch.setenv("S3_BUCKETS", "lumi-ai-index, lumi-ai-backup, lumi-ai-index")
    assert bootstrap_main() == 0
    assert created_main == ["lumi-ai-index", "lumi-ai-backup"]
