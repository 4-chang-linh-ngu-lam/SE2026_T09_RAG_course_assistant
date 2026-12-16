"""Tests for Blue/Green generations, coverage gate, fencing, rollback, HTTP embedder & S3/Qdrant build."""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import ClassVar
from uuid import uuid4

import numpy as np
import pytest
from qdrant_client import QdrantClient
from rag.contracts.indexing import IndexingKey
from rag.embedding.http_embedding import HttpEmbeddingEncoder
from rag.indexing.artifact_store import S3CorpusStore
from rag.indexing.qdrant_store import QdrantCorpusIndex, collection_name
from rag.storage.s3 import S3Storage
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from app.config import Settings
from app.modules.indexing.builder import build_and_publish_version
from app.modules.indexing.generations import (
    IndexingAttemptConflict,
    IndexingCoverageError,
    IndexingFencingError,
    IndexingGenerationError,
    IndexingRunRepository,
)
from app.modules.indexing.models import (
    DocumentIndexingRun,
    GenerationStatus,
    IndexedDocumentVersion,
    IndexingRunStatus,
)
from app.runtime.rag_runtime import RagRuntime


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

    def create_multipart_upload(self, **req):
        uid = uuid4().hex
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


class _Counter:
    identity: ClassVar[dict] = {"adapter": "test-bg-counter", "unit": "tokens"}

    def count(self, value: str) -> int:
        return max(1, len(value.split()))


class _StubEncoder:
    counter: ClassVar[_Counter] = _Counter()
    identity: ClassVar[dict] = {
        "adapter": "idp-http-embedding-1",
        "model": "baai/bge-m3",
        "endpoint_url": "http://localhost:8080/v1/embeddings",
        "dimension": 4,
        "passage_prefix": "",
        "query_prefix": "",
    }

    def canary_vectors(self) -> list[list[float]]:
        return [[0.5, 0.5, 0.5, 0.5]]

    def encode(self, texts, *, role="passage", cache_dir=None, cache_queries=False, batch_size=4, progress=None):
        del role, cache_dir, cache_queries, batch_size, progress
        arr = np.tile(np.asarray([0.5, 0.5, 0.5, 0.5], dtype=np.float32), (len(texts), 1))
        return arr, {"count": len(texts)}


class _FakeDocumentClient:
    def __init__(self, canonical_payload: dict):
        self.canonical_payload = canonical_payload

    async def canonical_artifact(self, grant, correlation_id: str):
        del grant, correlation_id
        return self.canonical_payload


def test_blue_green_generation_invariants_fencing_coverage_and_rollback(sqlite_db):
    repo = IndexingRunRepository(sqlite_db.SessionLocal)

    # Invariant 1: at most one ACTIVE generation.
    gen_blue = repo.ensure_active_generation("blue")
    assert repo.ensure_active_generation("blue-dup")["id"] == gen_blue["id"]
    with pytest.raises(IntegrityError):
        repo.create_generation("second-active", status=GenerationStatus.ACTIVE)

    # Invariant 2 & 3: claim, active lease conflict, fencing, expiry reclaim, idempotent VERIFIED reuse.
    vid1 = str(uuid4())
    vid2 = str(uuid4())
    sha1 = "1" * 64
    sha2 = "2" * 64
    key1 = IndexingKey(vid1, sha1, {"model": "bge-m3", "v": 1})
    key2 = IndexingKey(vid2, sha2, {"model": "bge-m3", "v": 1})

    tok_a = uuid4()
    claim1 = repo.start_indexing(gen_blue["id"], key1, attempt_token=tok_a, worker_id="w1", lease_seconds=60)
    assert claim1["claimed"] is True
    run1_id = claim1["run"]["id"]

    # Competing attempt rejected while lease is active.
    with pytest.raises(IndexingAttemptConflict):
        repo.start_indexing(gen_blue["id"], key1, attempt_token=uuid4(), worker_id="w2", lease_seconds=60)

    # Wrong attempt_token fails fencing on heartbeat, complete, and fail.
    wrong_tok = uuid4()
    with pytest.raises(IndexingFencingError):
        repo.heartbeat_indexing(run1_id, wrong_tok, worker_id="w1", lease_seconds=60)
    with pytest.raises(IndexingFencingError):
        repo.complete_indexing(run1_id, wrong_tok, artifact_manifest_key="k", artifact_manifest_sha256="a" * 64)
    with pytest.raises(IndexingFencingError):
        repo.fail_indexing(run1_id, wrong_tok, error_code="ERR")

    # Complete blue run1 and check unchanged VERIFIED reuse.
    verified1 = repo.complete_indexing(
        run1_id,
        tok_a,
        artifact_manifest_key=f"generations/{gen_blue['id']}/{vid1}/a/manifest.json",
        artifact_manifest_sha256="a" * 64,
        qdrant_collection="lumi_blue",
    )
    assert verified1["status"] == "VERIFIED"
    reclaim_verified = repo.start_indexing(
        gen_blue["id"], key1, attempt_token=uuid4(), worker_id="w2", lease_seconds=60
    )
    assert reclaim_verified["claimed"] is False

    # Force a second run on blue to expire and be requeued by lease monitor, then reclaimed.
    tok_exp = uuid4()
    repo.start_indexing(gen_blue["id"], key2, attempt_token=tok_exp, worker_id="w-dead", lease_seconds=10)
    from datetime import UTC, datetime, timedelta

    with sqlite_db.SessionLocal.begin() as session:
        session.execute(
            update(DocumentIndexingRun)
            .where(DocumentIndexingRun.attempt_token == tok_exp)
            .values(lease_expires_at=datetime.now(UTC) - timedelta(seconds=30))
        )
    expired_ids = repo.requeue_expired_indexing(gen_blue["id"])
    assert len(expired_ids) == 1
    assert repo.status_counts(gen_blue["id"]).get("FAILED") == 1

    # Reclaim succeeds after expiry/failure.
    tok_b = uuid4()
    reclaim_after_fail = repo.start_indexing(gen_blue["id"], key2, attempt_token=tok_b, worker_id="w-alive", lease_seconds=60)
    assert reclaim_after_fail["claimed"] is True
    repo.complete_indexing(
        reclaim_after_fail["run"]["id"],
        tok_b,
        artifact_manifest_key=f"generations/{gen_blue['id']}/{vid2}/b/manifest.json",
        artifact_manifest_sha256="b" * 64,
    )

    # Invariant 4: Green coverage gate blocks premature activation, then switches atomically.
    gen_green = repo.create_generation("green", status=GenerationStatus.BUILDING)
    tok_g1 = uuid4()
    g_claim1 = repo.start_indexing(gen_green["id"], key1, attempt_token=tok_g1, worker_id="w-g", lease_seconds=60)
    repo.complete_indexing(
        g_claim1["run"]["id"],
        tok_g1,
        artifact_manifest_key=f"generations/{gen_green['id']}/{vid1}/g/manifest.json",
        artifact_manifest_sha256="c" * 64,
    )
    with pytest.raises(IndexingCoverageError):
        repo.activate_generation(gen_green["id"], [key1, key2])
    # Failed activation must keep blue active.
    assert repo.active_generation()["id"] == gen_blue["id"]

    tok_g2 = uuid4()
    g_claim2 = repo.start_indexing(gen_green["id"], key2, attempt_token=tok_g2, worker_id="w-g", lease_seconds=60)
    repo.complete_indexing(
        g_claim2["run"]["id"],
        tok_g2,
        artifact_manifest_key=f"generations/{gen_green['id']}/{vid2}/g/manifest.json",
        artifact_manifest_sha256="d" * 64,
    )
    activated = repo.activate_generation(gen_green["id"], [key1, key2])
    assert activated["status"] == "ACTIVE"
    assert repo.active_generation()["id"] == gen_green["id"]
    assert repo.get_generation(gen_blue["id"])["status"] == "RETIRED"

    # Cannot index into RETIRED generation.
    with pytest.raises(IndexingGenerationError):
        repo.start_indexing(gen_blue["id"], IndexingKey(str(uuid4()), "3" * 64, {"v": 1}), attempt_token=uuid4())

    # Invariant 5: Safe rollback restores blue without dropping green runs.
    rolled = repo.rollback_generation(gen_blue["id"])
    assert rolled["id"] == gen_blue["id"]
    assert rolled["status"] == "ACTIVE"
    assert repo.get_generation(gen_green["id"])["status"] == "RETIRED"
    assert repo.status_counts(gen_green["id"]).get("VERIFIED", 0) >= 1

    # Refuses rollback to a retired empty generation.
    empty_retired = repo.create_generation("empty-retired", status=GenerationStatus.RETIRED)
    with pytest.raises(IndexingCoverageError):
        repo.rollback_generation(empty_retired["id"])

    assert repo.mark_deleted([vid1]) == 2


def test_rag_runtime_http_embedding_no_llm_fallback_and_ssrf_config(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "llm-only-secret")
    monkeypatch.delenv("AI_EMBEDDING_API_KEY", raising=False)

    with pytest.raises(ValueError, match="https://"):
        Settings(
            ai_environment="local_dev",
            ai_embedding_mode="http",
            ai_embedding_api_url="http://api.openai.com/v1/embeddings",
        )

    settings = Settings(
        ai_environment="local_dev",
        ai_index_root=tmp_path,
        ai_embedding_mode="http",
        ai_embedding_api_url="http://tei-embed:80/v1/embeddings",
        ai_embedding_model="baai/bge-m3",
        ai_qdrant_url="http://localhost:6333",
    )
    runtime = RagRuntime(settings, process_role="worker")
    try:
        assert runtime.has_embedding_config() is True
        enc = runtime.encoder()
        assert isinstance(enc, HttpEmbeddingEncoder)
        assert enc.api_key is None  # Dedicated AI_EMBEDDING_API_KEY only; never fallback to LLM_API_KEY.
        q_index = runtime.qdrant_index()
        assert q_index is not None
        assert q_index.max_groups == settings.ai_qdrant_max_groups
        # ADR-002 §2.4 defaults.
        assert (q_index.max_groups, q_index.overfetch_factor, q_index.exact_threshold) == (
            256,
            2,
            10000,
        )
    finally:
        asyncio.run(runtime.close())


def test_builder_s3_mode_wires_persistent_indexer_and_qdrant(sqlite_db, tmp_path, monkeypatch):
    monkeypatch.setenv("AI_S3_ACCESS_KEY", "ak-test")
    monkeypatch.setenv("AI_S3_SECRET_KEY", "sk-test-local-only")
    settings = Settings(
        ai_environment="local_dev",
        ai_storage_mode="s3",
        ai_s3_bucket="lumi-test-bucket",
        ai_bundle_cache_root=tmp_path / "cache",
        ai_index_root=tmp_path / "cache",
        ai_embedding_mode="http",
        ai_embedding_api_url="http://localhost:8080/v1/embeddings",
    )
    settings.ai_bundle_cache_root.mkdir(parents=True, exist_ok=True)
    runtime = RagRuntime(settings, database=sqlite_db, process_role="worker")

    fake_s3 = _FakeS3()
    storage = S3Storage.__new__(S3Storage)
    storage.client = fake_s3
    storage.bucket = "lumi-test-bucket"
    storage.capabilities = {"read", "write", "delete", "list"}
    storage.read_only = False
    storage.server_side_encryption = None
    storage.sse_kms_key_id = None
    storage.key_prefix = ""
    corpus_store = S3CorpusStore(storage)
    qdrant_mem = QdrantCorpusIndex(QdrantClient(":memory:"))
    stub_encoder = _StubEncoder()

    monkeypatch.setattr(runtime, "corpus_store", lambda: corpus_store)
    monkeypatch.setattr(runtime, "qdrant_index", lambda: qdrant_mem)
    monkeypatch.setattr(runtime, "encoder", lambda: stub_encoder)

    doc_id = uuid4()
    ver_id = uuid4()
    canonical_doc = {
        "schema_version": "canonical.v1",
        "document_id": str(doc_id),
        "document_version_id": str(ver_id),
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"id": "b1", "type": "Heading", "text": "Chương 1"},
                    {
                        "id": "b2",
                        "type": "Text",
                        "text": "Phương trình bậc hai và nghiệm thực của đa thức.",
                    },
                ],
            }
        ],
    }
    canonical_sha = hashlib.sha256(b"canonical-doc").hexdigest()

    try:
        outcome = asyncio.run(
            build_and_publish_version(
                sqlite_db,
                runtime,
                _FakeDocumentClient(canonical_doc),
                document_id=doc_id,
                document_version_id=ver_id,
                correlation_id=str(uuid4()),
                canonical_sha256=canonical_sha,
                load_reranker=False,
            )
        )
        assert outcome == "published"
    finally:
        asyncio.run(runtime.close())

    with sqlite_db.SessionLocal() as session:
        indexed = session.get(IndexedDocumentVersion, ver_id)
        assert indexed is not None
        assert indexed.storage_backend == "s3"
        assert indexed.indexing_run_id is not None
        run = session.get(DocumentIndexingRun, indexed.indexing_run_id)
        assert run is not None
        assert run.status == IndexingRunStatus.VERIFIED
        assert run.qdrant_collection == collection_name(run.generation_id)
        # No leftover staging directory left in cache root.
        staging = Path(settings.ai_bundle_cache_root) / ".staging"
        assert not staging.exists() or list(staging.iterdir()) == []
