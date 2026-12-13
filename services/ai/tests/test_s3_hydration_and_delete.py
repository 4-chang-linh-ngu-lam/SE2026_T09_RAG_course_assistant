from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import ClassVar
from uuid import uuid4

import numpy as np
import pytest
from rag.indexing.artifact_store import S3CorpusStore
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.storage.s3 import S3Storage

from app.config import Settings
from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.indexing.corpora import _published_corpora
from app.modules.indexing.models import (
    DocumentIndexingRun,
    IndexedDocumentVersion,
    IndexingRunStatus,
    IndexStatus,
    RetrievalGeneration,
)
from app.modules.indexing.service import mark_version_deleted, publish_generation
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

    def list_objects_v2(self, *, Bucket: str, Prefix: str = "", ContinuationToken=None):
        contents = [
            {"Key": key, "Size": len(val[0])}
            for (bucket, key), val in sorted(self.objects.items())
            if bucket == Bucket and key.startswith(Prefix)
        ]
        return {"Contents": contents, "IsTruncated": False}

    def delete_object(self, *, Bucket: str, Key: str):
        self.objects.pop((Bucket, Key), None)
        return {}


class _Counter:
    identity: ClassVar[dict] = {"name": "ai-s3-word-counter", "version": "1", "unit": "tokens"}

    def count(self, value: str) -> int:
        return len(value.split()) + 2


class _Encoder:
    counter: ClassVar[_Counter] = _Counter()
    identity: ClassVar[dict] = {
        "name": "ai-s3-encoder",
        "dimension": 4,
        "passage_prefix": "",
        "query_prefix": "",
    }

    def canary_vectors(self) -> list[list[float]]:
        return [[0.5, 0.5, 0.5, 0.5]]

    def encode(self, texts, *, role: str, batch_size: int = 4, progress=None):
        rows = []
        for text in texts:
            v = float((len(text) % 11) + 1)
            vec = np.asarray([1.0, v, 0.5, 0.25], dtype=np.float32)
            vec /= np.linalg.norm(vec)
            rows.append(vec)
        return np.asarray(rows, dtype=np.float32), {"items": len(texts), "role": role}


def test_settings_s3_validation_fails_closed_on_placeholder_secret(monkeypatch):
    monkeypatch.delenv("AI_S3_ACCESS_KEY", raising=False)
    monkeypatch.delenv("AI_S3_SECRET_KEY", raising=False)
    with pytest.raises(ValueError, match="AI_S3_BUCKET"):
        Settings(ai_storage_mode="s3", ai_environment="service")
    with pytest.raises(ValueError, match="forbidden outside local_dev"):
        Settings(
            ai_storage_mode="s3",
            ai_environment="service",
            ai_s3_bucket="lumi-ai-index",
            ai_s3_access_key="ai-key",
            ai_s3_secret_key="change-me-ai-rustfs-local-only",
        )
    ok = Settings(
        ai_storage_mode="s3",
        ai_environment="local_dev",
        ai_s3_bucket="lumi-ai-index",
        ai_s3_access_key="ai-key",
        ai_s3_secret_key="change-me-ai-rustfs-local-only",
    )
    assert ok.ai_storage_mode == "s3"


def test_s3_hydration_after_cache_wipe_causes_zero_rebuilds_and_delete_clears_runs(
    sqlite_db, tmp_path
):
    db = sqlite_db
    fake_s3 = _FakeS3()
    store = S3CorpusStore(S3Storage("lumi-ai-index", client=fake_s3))
    cache_root = tmp_path / "cache"
    cache_root.mkdir()

    settings = Settings(
        ai_environment="local_dev",
        ai_storage_mode="s3",
        ai_s3_bucket="lumi-ai-index",
        ai_s3_access_key="ai-key",
        ai_s3_secret_key="change-me-local",
        ai_bundle_cache_root=cache_root,
    )
    runtime = RagRuntime(settings, process_role="api")
    runtime._corpus_store = store

    doc_id, ver_id, gen_id = uuid4(), uuid4(), uuid4()
    text = "# Chương 1\n\nCông thức nghiệm phương trình bậc hai: Δ = b^2 - 4ac.\n" * 6
    src_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    staging = tmp_path / "staging"
    build_corpus([TextDocument(str(ver_id), text)], staging, encoder=_Encoder(), max_tokens=48)
    ref = store.upload(
        staging, generation_id=str(gen_id), document_version_id=str(ver_id), attempt_id="a1"
    )
    hydrated = store.hydrate_to_cache(ref, cache_root)

    with db.SessionLocal.begin() as session:
        gen_row = RetrievalGeneration(
            id=gen_id, name="G1", status="ACTIVE", configuration={"encoder": "test"}
        )
        session.add(gen_row)
        session.flush()
        run_row = DocumentIndexingRun(
            id=uuid4(),
            generation_id=gen_id,
            document_version_id=ver_id,
            canonical_sha256=src_sha,
            indexing_identity={"test": True},
            indexing_identity_hash="a" * 64,
            status=IndexingRunStatus.VERIFIED.value,
            manifest_key=ref.manifest_key,
            manifest_sha256=ref.manifest_sha256,
        )
        session.add(run_row)
        session.flush()
        publish_generation(
            session,
            artifact_root=cache_root,
            document_version_id=ver_id,
            generation_id=gen_id,
            source_id=str(ver_id),
            source_sha256=src_sha,
            expected_generation_id=None,
            encoder=_Encoder(),
            storage_backend="s3",
            artifact_manifest_key=ref.manifest_key,
            artifact_manifest_sha256=ref.manifest_sha256,
            indexing_run_id=run_row.id,
            validated_directory=hydrated,
        )

    # Wipe entire local cache (simulates fresh AI replica startup) -> 0 rebuilds triggered.
    shutil.rmtree(cache_root / "bundles")
    snapshot = GrantSnapshot(
        class_id=uuid4(),
        school_id=uuid4(),
        grants=(ActiveGrant(document_id=doc_id, document_version_id=ver_id, source_id=str(ver_id)),),
    )
    found = list(_published_corpora(db, runtime, snapshot))
    assert len(found) == 1
    assert found[0][2] == Path(cache_root).resolve() / "bundles" / ref.manifest_sha256
    assert (found[0][2] / "embeddings" / "canary.json").is_file()
    assert runtime.versions_needing_rebuild() == {}

    # mark_version_deleted marks indexing run DELETED and clears READY pointer idempotently.
    with db.SessionLocal.begin() as session:
        mark_version_deleted(session, runtime, ver_id)
    with db.SessionLocal() as session:
        idx = session.get(IndexedDocumentVersion, ver_id)
        assert idx is not None
        assert idx.status == IndexStatus.FAILED
        assert idx.error_code == "DOCUMENT_DELETED"
        assert idx.artifact_manifest_key is None
        run = session.query(DocumentIndexingRun).filter_by(document_version_id=ver_id).one()
        assert run.status == IndexingRunStatus.DELETED.value
        assert run.updated_at is not None
