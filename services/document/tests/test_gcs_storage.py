from io import BytesIO

import pytest

from app.common.config import Settings
from app.common.storage import GcsStorageBackend, StorageIntegrityError


class FakeBlob:
    def __init__(self, objects: dict[str, bytes], name: str):
        self.objects = objects
        self.name = name
        self.metadata = None

    def upload_from_file(self, source, *, rewind, size, checksum):
        assert rewind is False
        assert checksum == "auto"
        self.objects[self.name] = source.read(size)

    def open(self, mode):
        assert mode == "rb"
        return BytesIO(self.objects[self.name])

    def exists(self):
        return self.name in self.objects

    def delete(self):
        self.objects.pop(self.name, None)


class FakeBucket:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def blob(self, name):
        return FakeBlob(self.objects, name)


def test_gcs_storage_uses_prefix_and_checks_uploaded_bytes():
    bucket = FakeBucket()
    storage = GcsStorageBackend(bucket, prefix="documents")
    data = b"immutable PDF bytes"

    digest = storage.save_file("source/1.pdf", BytesIO(data))

    assert bucket.objects["documents/source/1.pdf"] == data
    assert storage.read_bytes("source/1.pdf", expected_sha256=digest) == data
    assert storage.exists("source/1.pdf")
    storage.delete("source/1.pdf")
    assert not storage.exists("source/1.pdf")


def test_gcs_storage_rejects_bad_keys_and_checksum_mismatch():
    bucket = FakeBucket()
    storage = GcsStorageBackend(bucket, prefix="documents")
    with pytest.raises(ValueError, match="Invalid storage key"):
        storage.save_bytes("../private", b"data")
    with pytest.raises(StorageIntegrityError, match="checksum"):
        storage.save_file("source/1.pdf", BytesIO(b"data"), expected_sha256="0" * 64)
    assert bucket.objects == {}


def test_gcs_health_check_cleans_up_its_probe_object():
    bucket = FakeBucket()
    storage = GcsStorageBackend(bucket, prefix="documents")

    assert storage.check_ready()
    assert bucket.objects == {}


def test_gcs_configuration_requires_a_bucket():
    with pytest.raises(ValueError, match="DOCUMENT_GCS_BUCKET_NAME"):
        Settings(_env_file=None, document_storage_backend="gcs")


def test_document_cloud_run_environment_names_bind_to_service_origins(monkeypatch):
    monkeypatch.setenv("DOCUMENT_CORE_API_URL", "https://core.example.run.app")
    monkeypatch.setenv("DOCUMENT_AI_API_URL", "https://ai.example.run.app")
    config = Settings(_env_file=None)

    assert str(config.core_api_url) == "https://core.example.run.app"
    assert config.ai_api_url == "https://ai.example.run.app"
