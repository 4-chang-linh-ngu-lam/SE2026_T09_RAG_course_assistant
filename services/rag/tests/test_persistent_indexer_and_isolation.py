"""Tests for IndexingKey, build_indexing_identity, leases, spawn isolation, and PersistentCorpusIndexer."""

from __future__ import annotations

import hashlib
import os
import time
import uuid
from pathlib import Path
from typing import ClassVar

import numpy as np
import pytest
from qdrant_client import QdrantClient

from rag.contracts.indexing import IndexingKey, build_indexing_identity
from rag.indexing.artifact_store import S3CorpusStore
from rag.indexing.persistent import PersistentCorpusIndexer
from rag.indexing.qdrant_store import QdrantCorpusIndex, collection_name
from rag.indexing.rag_corpus import TextDocument
from rag.ingestion.leases import LeaseHeartbeat
from rag.storage.s3 import S3Storage
from rag.worker.isolation import StageExecutionError, run_isolated


class _StubCounter:
    identity: ClassVar[dict] = {"adapter": "test-persist-counter", "unit": "tokens"}

    def count(self, text: str) -> int:
        return max(1, len(text.split()))


class _StubEncoder:
    def __init__(self, *, threads: int = 2):
        self.counter = _StubCounter()
        self.identity = {
            "adapter": "idp-http-embedding-1",
            "model": "baai/bge-m3",
            "endpoint_url": "http://localhost:8080/v1/embeddings",
            "dimension": 4,
            "intra_threads": threads,
            "providers": ["CPUExecutionProvider"],
            "passage_prefix": "",
            "query_prefix": "",
        }

    def canary_vectors(self):
        return [[1.0, 0.0, 0.0, 0.0]]

    def encode(
        self,
        texts,
        *,
        role="passage",
        cache_dir=None,
        cache_queries=False,
        batch_size=4,
        progress=None,
    ):
        del role, cache_dir, cache_queries, batch_size, progress
        arr = np.tile(np.asarray([0.5, 0.5, 0.5, 0.5], dtype=np.float32), (len(texts), 1))
        return arr, {"count": len(texts)}


def _picklable_stub_factory():
    return _StubEncoder()


def _isolated_ok(x: int) -> int:
    return x + 41


def _isolated_fail():
    raise ValueError("boom from child")


def _isolated_hang():
    time.sleep(5)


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
        chunk = self._data[self._pos : self._pos + size]
        self._pos += len(chunk)
        return chunk


class _FakeS3Client:
    def __init__(self):
        self.objects: dict[tuple[str, str], tuple[bytes, dict[str, str]]] = {}
        self.uploads: dict[str, tuple[dict, list[tuple[int, bytes]]]] = {}

    def head_object(self, *, Bucket: str, Key: str):
        item = self.objects.get((Bucket, Key))
        if item is None:
            raise _FakeS3Error("404")
        return {"ContentLength": len(item[0]), "Metadata": item[1]}

    def put_object(self, **req):
        self.objects[(req["Bucket"], req["Key"])] = (req["Body"], dict(req["Metadata"]))

    def get_object(self, *, Bucket: str, Key: str):
        item = self.objects.get((Bucket, Key))
        if item is None:
            raise _FakeS3Error("NoSuchKey")
        return {"Body": _Body(item[0])}

    def create_multipart_upload(self, **req):
        uid = uuid.uuid4().hex
        self.uploads[uid] = (req, [])
        return {"UploadId": uid}

    def upload_part(self, **req):
        self.uploads[req["UploadId"]][1].append((req["PartNumber"], req["Body"]))
        return {"ETag": hashlib.md5(req["Body"]).hexdigest()}

    def complete_multipart_upload(self, **req):
        meta, parts = self.uploads.pop(req["UploadId"])
        data = b"".join(body for _, body in sorted(parts))
        self.objects[(req["Bucket"], req["Key"])] = (data, dict(meta["Metadata"]))

    def abort_multipart_upload(self, **req):
        self.uploads.pop(req["UploadId"], None)


def _make_fake_storage() -> S3Storage:
    storage = S3Storage.__new__(S3Storage)
    storage.client = _FakeS3Client()
    storage.bucket = "lumi-test"
    storage.capabilities = {"read", "write", "delete", "list"}
    storage.read_only = False
    storage.server_side_encryption = None
    storage.sse_kms_key_id = None
    storage.key_prefix = ""
    return storage


class _FakeRepo:
    def __init__(self):
        self.runs: dict[tuple, dict] = {}
        self.by_id: dict[str, dict] = {}
        self.heartbeats = 0
        self.failed_codes: list[str] = []

    def start_indexing(self, generation_id, key: IndexingKey, *, attempt_token, worker_id, lease_seconds):
        del worker_id, lease_seconds
        k = (str(generation_id), key.document_version_id, key.canonical_sha256, key.identity_hash)
        existing = self.runs.get(k)
        if existing and existing["status"] == "VERIFIED":
            return {"run": existing, "claimed": False}
        rid = str(uuid.uuid4())
        row = {
            "id": rid,
            "generation_id": str(generation_id),
            "document_version_id": key.document_version_id,
            "canonical_sha256": key.canonical_sha256,
            "indexing_identity_hash": key.identity_hash,
            "status": "RUNNING",
            "attempt_token": str(attempt_token),
        }
        self.runs[k] = row
        self.by_id[rid] = row
        return {"run": row, "claimed": True}

    def heartbeat_indexing(self, run_id, attempt_token, *, worker_id, lease_seconds):
        del run_id, attempt_token, worker_id, lease_seconds
        self.heartbeats += 1

    def complete_indexing(self, run_id, attempt_token, *, artifact_manifest_key, artifact_manifest_sha256, qdrant_collection=None):
        row = self.by_id[str(run_id)]
        assert row["attempt_token"] == str(attempt_token)
        row.update(
            {
                "status": "VERIFIED",
                "manifest_key": artifact_manifest_key,
                "manifest_sha256": artifact_manifest_sha256,
                "artifact_manifest_key": artifact_manifest_key,
                "artifact_manifest_sha256": artifact_manifest_sha256,
                "qdrant_collection": qdrant_collection,
            }
        )
        return row

    def fail_indexing(self, run_id, attempt_token, *, error_code):
        row = self.by_id[str(run_id)]
        assert row["attempt_token"] == str(attempt_token)
        row["status"] = "FAILED"
        row["error_code"] = error_code
        self.failed_codes.append(error_code)


def _services_pythonpath() -> str:
    # Allow Windows `spawn` workers to import `rag` cleanly when run under `pytest -c rag/pytest.ini`.
    services_root = str(Path(__file__).resolve().parents[2])
    existing = os.environ.get("PYTHONPATH", "")
    return f"{services_root}{os.pathsep}{existing}" if existing else services_root


def test_build_indexing_identity_strips_runtime_keys_and_tracks_version_changes():
    e1 = _StubEncoder(threads=2)
    e2 = _StubEncoder(threads=8)
    id1 = build_indexing_identity(
        encoder_identity=e1.identity,
        chunk_max_tokens=384,
        batch_size=4,
        canary_vectors=[[1.0, 0.0]],
    )
    id2 = build_indexing_identity(
        encoder_identity=e2.identity,
        chunk_max_tokens=384,
        batch_size=4,
        canary_vectors=[[1.0, 0.0]],
    )
    sha = "a" * 64
    k1 = IndexingKey("ver-1", sha, id1)
    k2 = IndexingKey("ver-1", sha, id2)
    assert k1.identity_hash == k2.identity_hash

    id_diff_canary = build_indexing_identity(
        encoder_identity=e1.identity,
        chunk_max_tokens=384,
        batch_size=4,
        canary_vectors=[[0.0, 1.0]],
    )
    assert IndexingKey("ver-1", sha, id_diff_canary).identity_hash != k1.identity_hash

    id_diff_proj = build_indexing_identity(
        encoder_identity=e1.identity,
        chunk_max_tokens=384,
        batch_size=4,
        projection_version="other-proj",
        canary_vectors=[[1.0, 0.0]],
    )
    assert IndexingKey("ver-1", sha, id_diff_proj).identity_hash != k1.identity_hash


def test_lease_heartbeat_renews_and_surfaces_error():
    beats = []
    with LeaseHeartbeat(lambda: beats.append(1), lease_seconds=3):
        time.sleep(1.3)
    assert len(beats) >= 1

    def broken():
        raise RuntimeError("lease lost")

    with pytest.raises(RuntimeError, match="lease lost"), LeaseHeartbeat(broken, lease_seconds=3):
        time.sleep(1.3)


def test_run_isolated_spawn_ok_error_and_timeout(monkeypatch):
    monkeypatch.setenv("PYTHONPATH", _services_pythonpath())
    assert run_isolated(_isolated_ok, 1, timeout_seconds=10, stage="add", error_code="ADD_ERR") == 42

    with pytest.raises(StageExecutionError) as exc_info:
        run_isolated(_isolated_fail, timeout_seconds=10, stage="boom", error_code="BOOM_CODE")
    assert exc_info.value.error_code == "BOOM_CODE"

    with pytest.raises(TimeoutError):
        run_isolated(_isolated_hang, timeout_seconds=0.3, stage="hang", error_code="HANG")


def test_persistent_corpus_indexer_verified_idempotent_isolated_and_cleanup(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", _services_pythonpath())
    storage = _make_fake_storage()
    store = S3CorpusStore(storage)
    repo = _FakeRepo()
    qdrant = QdrantCorpusIndex(QdrantClient(":memory:"))
    work_root = tmp_path / "work"
    indexer = PersistentCorpusIndexer(
        store,
        repo,
        work_root,
        worker_id="worker-1",
        lease_seconds=10,
        qdrant_index=qdrant,
    )
    gen_id = uuid.uuid4()
    vid = str(uuid.uuid4())
    doc = TextDocument(source_id=vid, text="# Chương 1\n\nHàm số liên tục.", format="markdown")
    sha = hashlib.sha256(doc.text.encode()).hexdigest()
    enc = _StubEncoder()

    res1 = indexer.index(doc, generation_id=gen_id, canonical_sha256=sha, encoder=enc)
    assert res1["status"] == "verified"
    assert res1["run"]["qdrant_collection"] == collection_name(gen_id)
    assert res1["qdrant"]["points"] >= 1

    # Unchanged re-run short-circuits to already_verified without rebuild.
    res2 = indexer.index(doc, generation_id=gen_id, canonical_sha256=sha, encoder=enc)
    assert res2["status"] == "already_verified"

    # Isolated spawn run using top-level picklable factory.
    isolated_indexer = PersistentCorpusIndexer(
        store,
        _FakeRepo(),
        tmp_path / "work_iso",
        worker_id="worker-iso",
        lease_seconds=10,
        qdrant_index=qdrant,
        corpus_timeout_seconds=15.0,
    )
    doc_iso = TextDocument(source_id=str(uuid.uuid4()), text="# Chương 2\n\nGiới hạn.", format="markdown")
    res_iso = isolated_indexer.index(
        doc_iso,
        generation_id=gen_id,
        canonical_sha256=hashlib.sha256(doc_iso.text.encode()).hexdigest(),
        encoder=enc,
        encoder_factory=_picklable_stub_factory,
        encoder_factory_kwargs={},
    )
    assert res_iso["status"] == "verified"

    # Failure cleans up staging work directory and marks run FAILED.
    class _BrokenStore:
        def upload(self, *args, **kwargs):
            raise RuntimeError("s3 upload unavailable")

    fail_work = tmp_path / "work_fail"
    fail_repo = _FakeRepo()
    fail_indexer = PersistentCorpusIndexer(store=_BrokenStore(), repository=fail_repo, work_root=fail_work)
    with pytest.raises(RuntimeError, match="s3 upload unavailable"):
        fail_indexer.index(
            TextDocument(source_id=str(uuid.uuid4()), text="# Lỗi\n\nNội dung kiểm thử.", format="markdown"),
            generation_id=gen_id,
            canonical_sha256="b" * 64,
            encoder=enc,
        )
    assert fail_repo.failed_codes == ["RuntimeError"]
    assert list(fail_work.iterdir()) == []
