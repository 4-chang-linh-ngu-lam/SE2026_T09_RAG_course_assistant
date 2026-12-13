from __future__ import annotations

import hashlib
import io
import os
import uuid
from pathlib import Path
from typing import ClassVar

import numpy as np
import pytest

from services.rag.indexing.artifact_store import CORPUS_FILES, S3CorpusStore
from services.rag.indexing.rag_corpus import TextDocument, build_corpus
from services.rag.storage.s3 import S3Storage, StorageConflictError, StorageError


class FakeS3Error(Exception):
    def __init__(self, code):
        self.response = {"Error": {"Code": code}}


class Body:
    def __init__(self, data):
        self.data = data
        self.position = 0

    def read(self, size=-1):
        if size is None or size < 0:
            size = len(self.data) - self.position
        start = self.position
        self.position = min(len(self.data), self.position + size)
        return self.data[start:self.position]


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.put_order = []
        self.multipart_uploads = {}
        self.multipart_parts = []

    def head_object(self, *, Bucket, Key):
        value = self.objects.get((Bucket, Key))
        if value is None:
            raise FakeS3Error("404")
        data, metadata = value
        return {"ContentLength": len(data), "Metadata": metadata}

    def put_object(self, **request):
        key = (request["Bucket"], request["Key"])
        if key in self.objects:
            raise FakeS3Error("412")
        data = request["Body"]
        self.objects[key] = (data, dict(request["Metadata"]))
        self.put_order.append(request["Key"])

    def get_object(self, *, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise FakeS3Error("NoSuchKey")
        return {"Body": Body(self.objects[(Bucket, Key)][0])}

    def delete_object(self, *, Bucket, Key):
        self.objects.pop((Bucket, Key), None)

    def head_bucket(self, *, Bucket):
        if not any(key[0] == Bucket for key in self.objects):
            raise FakeS3Error("404")

    def create_bucket(self, *, Bucket):
        return None

    def list_objects_v2(self, *, Bucket, Prefix="", **kwargs):
        contents = []
        for (bucket, key), (data, metadata) in sorted(self.objects.items()):
            if bucket == Bucket and key.startswith(Prefix):
                contents.append({
                    "Key": key,
                    "Size": len(data),
                    "LastModified": getattr(self, "last_modified", {}).get(key),
                })
        return {"Contents": contents, "IsTruncated": False}

    def create_multipart_upload(self, **request):
        upload_id = uuid.uuid4().hex
        self.multipart_uploads[upload_id] = request
        self.multipart_parts = []
        return {"UploadId": upload_id}

    def upload_part(self, **request):
        self.multipart_parts.append((request["PartNumber"], request["Body"]))
        return {"ETag": hashlib.md5(request["Body"]).hexdigest()}

    def complete_multipart_upload(self, **request):
        upload_id = request["UploadId"]
        metadata = self.multipart_uploads.pop(upload_id)
        data = b"".join(payload for _, payload in sorted(self.multipart_parts))
        self.objects[(request["Bucket"], request["Key"])] = (data, dict(metadata["Metadata"]))
        self.put_order.append(request["Key"])

    def abort_multipart_upload(self, **request):
        self.multipart_uploads.pop(request["UploadId"], None)


class Counter:
    identity: ClassVar[dict] = {"name": "data-stack-word-counter", "version": "1", "unit": "tokens"}

    def count(self, value):
        return len(value.split()) + 2


class Encoder:
    counter: ClassVar[Counter] = Counter()
    identity: ClassVar[dict] = {
        "name": "data-stack-deterministic-encoder",
        "dimension": 2,
        "passage_prefix": "",
        "query_prefix": "",
    }

    def encode(self, texts, *, role, batch_size=4, progress=None):
        rows = []
        for text in texts:
            value = float(len(text) % 17 + 1)
            rows.append([1.0 / np.sqrt(1 + value * value), value / np.sqrt(1 + value * value)])
        return np.asarray(rows, dtype=np.float32), {"items": len(texts)}


def corpus(directory: Path) -> TextDocument:
    document = TextDocument("doc-version-1", "# Bài 1\n\nNước sôi ở 100 °C. " * 20)
    build_corpus([document], directory, encoder=Encoder(), max_tokens=40)
    return document


def test_immutable_s3_writes_are_idempotent_and_checksummed():
    client = FakeS3()
    storage = S3Storage("rag-test", client=client)
    payload = b"canonical"

    first = storage.put_bytes("a/manifest.json", payload)
    second = storage.put_bytes("a/manifest.json", payload)

    assert first == second
    assert first.sha256 == hashlib.sha256(payload).hexdigest()
    assert storage.read_bytes("a/manifest.json", expected_sha256=first.sha256) == payload
    assert len(client.put_order) == 1
    with pytest.raises(StorageConflictError):
        storage.put_bytes("a/manifest.json", b"different")
    with pytest.raises(StorageError):
        storage.read_bytes("a/manifest.json", expected_sha256="0" * 64)
    with pytest.raises(ValueError):
        storage.head("../secret")


def test_multipart_stream_is_checksummed_and_idempotent():
    client = FakeS3()
    storage = S3Storage("rag-test", client=client)
    payload = os.urandom(5 * 1024 * 1024 + 123)

    stored = storage.put_stream("large/source.pdf", io.BytesIO(payload))

    assert stored.size == len(payload)
    assert stored.sha256 == hashlib.sha256(payload).hexdigest()
    assert [len(data) for _, data in client.multipart_parts] == [5 * 1024 * 1024, 123]
    assert storage.put_stream("large/source.pdf", io.BytesIO(payload)) == stored
    with pytest.raises(StorageConflictError):
        storage.put_stream("large/source.pdf", io.BytesIO(payload + b"x"))


def test_multipart_aborts_when_stream_exceeds_limit():
    client = FakeS3()
    storage = S3Storage("rag-test", client=client)

    with pytest.raises(ValueError, match="upload limit"):
        storage.put_stream(
            "large/source.pdf",
            io.BytesIO(os.urandom(5 * 1024 * 1024 + 1)),
            max_bytes=5 * 1024 * 1024,
        )

    assert client.multipart_uploads == {}
    assert client.objects == {}


def test_storage_prefix_and_read_only_scopes_are_enforced():
    scoped = S3Storage("rag-test", client=FakeS3(), key_prefix="documents")
    scoped.put_bytes("documents/a.json", b"{}")

    with pytest.raises(PermissionError):
        scoped.put_bytes("ai/corpora/a.json", b"{}")
    with pytest.raises(PermissionError):
        scoped.list("ai/")
    with pytest.raises(PermissionError):
        S3Storage("rag-test", client=FakeS3(), read_only=True).put_bytes("a.json", b"{}")
    with pytest.raises(PermissionError):
        S3Storage("rag-test", client=FakeS3(), key_prefix="ai/corpora").head("documents/a.json")


def test_corpus_store_round_trip_uses_existing_loader(tmp_path):
    client = FakeS3()
    store = S3CorpusStore(S3Storage("rag-test", client=client))
    corpus(tmp_path / "source")

    reference = store.upload(
        tmp_path / "source",
        generation_id="generation-1",
        document_version_id="doc-version-1",
        attempt_id="attempt-1",
    )

    assert client.put_order[-1] == reference.manifest_key
    assert set(client.objects) == {
        ("rag-test", f"{reference.prefix}/{name}") for name in CORPUS_FILES
    }
    loaded = store.download(reference, tmp_path / "restored")
    assert loaded["manifest"]["sources"] == 1
    assert loaded["sources"]["doc-version-1"].startswith("# Bài 1")
    assert len(loaded["bundles"]) == 1


def test_corpus_store_rejects_changed_payload(tmp_path):
    client = FakeS3()
    store = S3CorpusStore(S3Storage("rag-test", client=client))
    corpus(tmp_path / "source")
    reference = store.upload(
        tmp_path / "source",
        generation_id="generation-1",
        document_version_id="doc-version-1",
        attempt_id="attempt-1",
    )
    key = ("rag-test", f"{reference.prefix}/sources.json")
    client.objects[key] = (b"[]", {"sha256": hashlib.sha256(b"[]").hexdigest()})

    with pytest.raises(ValueError, match="payload checksum mismatch"):
        store.download(reference, tmp_path / "restored")


@pytest.mark.integration
def test_s3_provider_conformance():
    if not os.environ.get("RAG_TEST_S3_ENDPOINT_URL"):
        pytest.skip("RAG_TEST_S3_ENDPOINT_URL is not configured")
    storage = S3Storage(
        os.environ["RAG_TEST_S3_BUCKET"],
        endpoint_url=os.environ["RAG_TEST_S3_ENDPOINT_URL"],
        access_key_id=os.environ.get("RAG_TEST_S3_ACCESS_KEY"),
        secret_access_key=os.environ.get("RAG_TEST_S3_SECRET_KEY"),
        region_name=os.environ.get("RAG_TEST_S3_REGION", "us-east-1"),
    )
    key = f"conformance/{uuid.uuid4()}/payload.bin"
    payload = os.urandom(1024)
    try:
        stored = storage.put_bytes(key, payload)
        assert storage.read_bytes(key, expected_sha256=stored.sha256) == payload
        assert storage.put_bytes(key, payload) == stored
        with pytest.raises(StorageConflictError):
            storage.put_bytes(key, payload + b"x")
    finally:
        storage.delete(key)


@pytest.mark.integration
def test_s3_multipart_conformance():
    if not os.environ.get("RAG_TEST_S3_ENDPOINT_URL"):
        pytest.skip("RAG_TEST_S3_ENDPOINT_URL is not configured")
    storage = S3Storage(
        os.environ["RAG_TEST_S3_BUCKET"],
        endpoint_url=os.environ["RAG_TEST_S3_ENDPOINT_URL"],
        access_key_id=os.environ.get("RAG_TEST_S3_ACCESS_KEY"),
        secret_access_key=os.environ.get("RAG_TEST_S3_SECRET_KEY"),
        region_name=os.environ.get("RAG_TEST_S3_REGION", "us-east-1"),
    )
    key = f"conformance/{uuid.uuid4()}/multipart.bin"
    payload = os.urandom(5 * 1024 * 1024 + 37)
    try:
        stored = storage.put_stream(key, io.BytesIO(payload))
        assert stored.size == len(payload)
        assert storage.read_bytes(key, expected_sha256=stored.sha256) == payload
        assert storage.put_stream(key, io.BytesIO(payload)) == stored
    finally:
        storage.delete(key)
