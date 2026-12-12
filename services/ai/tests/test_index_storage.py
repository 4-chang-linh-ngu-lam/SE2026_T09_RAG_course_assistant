from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import uuid4

import pytest

from app.runtime.index_storage import AIIndexStorage, IndexStorageError


class _PreconditionFailed(Exception):
    code = 412


class _Blob:
    def __init__(self, bucket, name):
        self.bucket = bucket
        self.name = name
        self.metadata = None
        self.generation = None
        self.size = None

    def upload_from_filename(self, path, *, if_generation_match):
        self._upload(Path(path).read_bytes(), if_generation_match)

    def upload_from_string(self, data, *, content_type, if_generation_match):
        del content_type
        self._upload(data, if_generation_match)

    def _upload(self, data, if_generation_match):
        if if_generation_match == 0 and self.name in self.bucket.objects:
            raise _PreconditionFailed
        previous = self.bucket.objects.get(self.name)
        self.generation = (previous[0] if previous else 0) + 1
        self.size = len(data)
        self.bucket.objects[self.name] = (
            self.generation,
            bytes(data),
            dict(self.metadata or (previous[2] if previous else {})),
        )

    def reload(self):
        try:
            self.generation, data, self.metadata = self.bucket.objects[self.name]
        except KeyError as exc:
            raise OSError("object missing") from exc
        self.size = len(data)

    def download_as_bytes(self, *, if_generation_match):
        generation, data, _ = self.bucket.objects[self.name]
        if generation != if_generation_match:
            raise OSError("generation changed")
        return data

    def download_to_file(self, output, *, if_generation_match):
        output.write(self.download_as_bytes(if_generation_match=if_generation_match))


class _Bucket:
    name = "lumi-test"

    def __init__(self):
        self.objects = {}

    def blob(self, name):
        return _Blob(self, name)


class _Client:
    def __init__(self):
        self.value = _Bucket()

    def bucket(self, name):
        assert name == self.value.name
        return self.value


def test_gcs_generation_round_trips_with_manifest_and_checksum(tmp_path):
    generation = uuid4()
    local = tmp_path / str(generation)
    local.mkdir()
    (local / "index.bin").write_bytes(b"immutable index")
    client = _Client()
    storage = AIIndexStorage(tmp_path, backend="gcs", bucket_name="lumi-test", client=client)

    artifact = storage.publish_generation(generation, local)
    assert artifact == f"gs://lumi-test/rag/indexes/generations/{generation}"
    materialized = storage.resolve_generation(generation, artifact)
    assert materialized is not None
    assert (materialized / "index.bin").read_bytes() == b"immutable index"

    storage.evict(generation)
    assert storage.resolve_generation(generation, artifact) is not None
    assert len(client.value.objects) == 2


def test_gcs_index_manifest_rejects_untrusted_path_shapes(tmp_path):
    generation = uuid4()
    local = tmp_path / str(generation)
    local.mkdir()
    (local / "index.bin").write_bytes(b"immutable index")
    client = _Client()
    storage = AIIndexStorage(tmp_path, backend="gcs", bucket_name="lumi-test", client=client)
    artifact = storage.publish_generation(generation, local)

    manifest_name = f"rag/indexes/generations/{generation}/generation.manifest.json"
    _, _, metadata = client.value.objects[manifest_name]
    corrupt = json.dumps(
        {
            "format": "lumi-ai-index-generation-v1",
            "generation_id": str(generation),
            "files": [{"path": ["not", "a", "path"], "sha256": "0" * 64, "size_bytes": 1}],
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    client.value.objects[manifest_name] = (
        2,
        corrupt,
        {**metadata, "lumi-sha256": hashlib.sha256(corrupt).hexdigest()},
    )

    with pytest.raises(IndexStorageError, match="object path is invalid"):
        storage.resolve_generation(generation, artifact)
