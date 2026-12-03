from datetime import UTC, datetime, timedelta
from io import BytesIO

import pytest

from document_service.storage.gcs import GoogleAPICallError, GoogleCloudStorage
from document_service.storage.interface import (
    InvalidStorageKey,
    ObjectAlreadyExists,
    ObjectNotFound,
    StorageSecurityError,
)


class _GcsError(GoogleAPICallError):
    def __init__(self, code):
        self.code = code


class _Blob:
    def __init__(self, bucket, name, generation=None):
        self.bucket = bucket
        self.name = name
        self.generation = generation
        self.metadata = None
        self.size = None
        self.updated = None

    def upload_from_file(self, source, *, rewind, size, if_generation_match):
        assert rewind is True
        if if_generation_match == 0 and self.name in self.bucket.objects:
            raise _GcsError(412)
        source.seek(0)
        content = source.read()
        assert len(content) == size
        self.bucket.generation += 1
        self.generation = self.bucket.generation
        self.size = len(content)
        self.updated = datetime.now(UTC)
        self.bucket.objects[self.name] = (content, dict(self.metadata or {}), self.generation, self.updated)

    def reload(self):
        if self.name not in self.bucket.objects:
            raise _GcsError(404)
        content, metadata, generation, updated = self.bucket.objects[self.name]
        self.metadata = metadata
        self.size = len(content)
        self.generation = generation
        self.updated = updated

    def open(self, mode):
        assert mode == "rb"
        item = self.bucket.objects.get(self.name)
        if item is None or (self.generation is not None and item[2] != self.generation):
            raise _GcsError(404)
        return BytesIO(item[0])

    def delete(self, *, if_generation_match):
        item = self.bucket.objects.get(self.name)
        if item is None:
            raise _GcsError(404)
        if item[2] != if_generation_match:
            raise _GcsError(412)
        del self.bucket.objects[self.name]


class _Bucket:
    def __init__(self):
        self.objects = {}
        self.generation = 0

    def blob(self, name, generation=None):
        return _Blob(self, name, generation)

    def list_blobs(self, prefix=""):
        for name in self.objects:
            if name.startswith(prefix):
                blob = _Blob(self, name)
                blob.reload()
                yield blob


class _Client:
    def __init__(self):
        self.test_bucket = _Bucket()

    def bucket(self, name):
        assert name == "lumi-mvp"
        return self.test_bucket


def test_gcs_write_is_immutable_and_metadata_contains_streamed_sha256():
    client = _Client()
    storage = GoogleCloudStorage("lumi-mvp", prefix="documents", client=client)
    result = storage.write("school/class/document/v1", BytesIO(b"course source"), chunk_size=3)

    assert result.size_bytes == 13
    assert result.sha256 == "fe378d7bf02424e40c5fd27303258d2fd96ffc8f38b28954ae9f7a88dd5cbfaa"
    assert storage.metadata("school/class/document/v1") == result
    assert storage.open_read("school/class/document/v1").read() == b"course source"
    with pytest.raises(ObjectAlreadyExists):
        storage.write("school/class/document/v1", BytesIO(b"replacement"))


def test_gcs_missing_and_tampered_metadata_fail_closed():
    storage = GoogleCloudStorage("lumi-mvp", client=_Client())
    assert storage.exists("class/document/v1") is False
    with pytest.raises(ObjectNotFound):
        storage.metadata("class/document/v1")
    with pytest.raises(InvalidStorageKey):
        storage.exists("../document")

    storage._bucket.objects["class/document/v1"] = (
        b"content",
        {},
        1,
        datetime.now(UTC),
    )
    with pytest.raises(StorageSecurityError):
        storage.metadata("class/document/v1")


def test_gcs_rejects_tampered_content_before_returning_stream():
    client = _Client()
    storage = GoogleCloudStorage("lumi-mvp", client=client)
    storage.write("class/document/v1", BytesIO(b"original"))
    content, metadata, generation, updated = client.test_bucket.objects["class/document/v1"]
    assert content == b"original"
    client.test_bucket.objects["class/document/v1"] = (b"altered!", metadata, generation, updated)
    with pytest.raises(StorageSecurityError, match="checksum"):
        storage.open_read("class/document/v1")
    with pytest.raises(StorageSecurityError, match="checksum"):
        storage.metadata("class/document/v1")


def test_gcs_enforces_size_bound_before_upload_and_download():
    client = _Client()
    storage = GoogleCloudStorage("lumi-mvp", client=client, max_object_bytes=4)
    with pytest.raises(StorageSecurityError, match="size limit"):
        storage.write("class/document/v1", BytesIO(b"large"))
    assert client.test_bucket.objects == {}
    unbounded = GoogleCloudStorage("lumi-mvp", client=client)
    unbounded.write("class/document/v1", BytesIO(b"large"))
    with pytest.raises(StorageSecurityError, match="size limit"):
        storage.open_read("class/document/v1")


def test_gcs_delete_uses_observed_generation_and_stale_temp_listing():
    client = _Client()
    storage = GoogleCloudStorage("lumi-mvp", prefix="documents", client=client)
    storage.write("class/document/v1", BytesIO(b"document"))
    now = datetime.now(UTC)
    client.test_bucket.objects["documents/class/.lumi-write-old.tmp"] = (
        b"temp",
        {},
        99,
        now - timedelta(hours=1),
    )

    stale = storage.list_stale_temporary_objects(now - timedelta(minutes=10))
    assert [item.temporary_key for item in stale] == ["class/.lumi-write-old.tmp"]
    assert storage.delete("class/document/v1") is True
    assert storage.delete("class/document/v1") is False
