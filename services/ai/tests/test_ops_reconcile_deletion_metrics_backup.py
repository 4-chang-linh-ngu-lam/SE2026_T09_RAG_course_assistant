"""Phase 4 tests: AI E2E delete, 2-pass reconcile, /metrics.prom & /alerts, rollout CLI, backup/restore, DB init."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import ClassVar
from uuid import uuid4

import numpy as np
import pytest
from conftest import create_sqlite_schema
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient
from rag.contracts.indexing import IndexingKey
from rag.indexing.artifact_store import S3CorpusStore
from rag.indexing.qdrant_store import QdrantCorpusIndex, collection_name
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.storage.s3 import S3Storage
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.background_worker import run_index_gc, run_index_step
from app.config import Settings
from app.integrations.document_client import LocalDevDocumentClient
from app.main import create_app
from app.modules.indexing.generations import IndexingRunRepository
from app.modules.indexing.models import (
    DocumentIndexingRun,
    GenerationStatus,
    IndexedDocumentVersion,
    IndexingRunStatus,
    IndexStatus,
    RetrievalGeneration,
)
from app.modules.indexing.reconcile import AiArtifactReconciler
from app.modules.indexing.reconcile import run_cli as run_reconcile_cli
from app.modules.indexing.rollout_cli import run_cli as run_rollout_cli
from app.modules.indexing.service import mark_version_deleted, publish_generation
from app.modules.tutor.models import (
    Conversation,
    Message,
    MessageRole,
    MessageStatus,
    TutorConfigRow,
    TutorMode,
)
from app.runtime.rag_runtime import RagRuntime
from ops.backup import AiMetadataBackupService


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
        self.objects: dict[tuple[str, str], tuple[bytes, dict[str, str], datetime]] = {}
        self.uploads: dict[str, tuple[dict, list[tuple[int, bytes]]]] = {}
        self.now = datetime.now(UTC)

    def head_object(self, *, Bucket: str, Key: str):
        val = self.objects.get((Bucket, Key))
        if val is None:
            raise _FakeS3Error("404")
        return {"ContentLength": len(val[0]), "Metadata": val[1], "LastModified": val[2]}

    def put_object(self, **req):
        self.objects[(req["Bucket"], req["Key"])] = (
            req["Body"],
            dict(req.get("Metadata", {})),
            self.now,
        )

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
        self.objects[(req["Bucket"], req["Key"])] = (
            data,
            dict(meta.get("Metadata", {})),
            self.now,
        )

    def list_objects_v2(self, *, Bucket: str, Prefix: str = "", ContinuationToken=None):
        contents = [
            {"Key": key, "Size": len(val[0]), "LastModified": val[2]}
            for (bucket, key), val in sorted(self.objects.items())
            if bucket == Bucket and key.startswith(Prefix)
        ]
        return {"Contents": contents, "IsTruncated": False}

    def delete_object(self, *, Bucket: str, Key: str):
        self.objects.pop((Bucket, Key), None)
        return {}


class _Counter:
    identity: ClassVar[dict] = {"name": "ai-p4-counter", "version": "1", "unit": "tokens"}

    def count(self, value: str) -> int:
        return len(value.split()) + 2


class _Encoder:
    counter: ClassVar[_Counter] = _Counter()
    identity: ClassVar[dict] = {
        "name": "ai-p4-encoder",
        "dimension": 4,
        "passage_prefix": "",
        "query_prefix": "",
    }

    def canary_vectors(self) -> list[list[float]]:
        return [[0.5, 0.5, 0.5, 0.5]]

    def encode(self, texts, *, role: str, batch_size: int = 4, progress=None):
        rows = []
        for text in texts:
            v = float((len(text) % 7) + 1)
            vec = np.asarray([1.0, v, 0.5, 0.25], dtype=np.float32)
            vec /= np.linalg.norm(vec)
            rows.append(vec)
        return np.asarray(rows, dtype=np.float32), {"items": len(texts), "role": role}


def _seed_indexed_version(
    db,
    store: S3CorpusStore,
    qdrant: QdrantCorpusIndex,
    cache_root: Path,
    *,
    generation_id=None,
    gen_name: str = "G1",
):
    doc_id, ver_id = uuid4(), uuid4()
    gen_id = generation_id if generation_id is not None else uuid4()
    text = "# Hàm số\n\nHàm số bậc hai có đồ thị là một parabol đối xứng qua trục.\n" * 6
    src_sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    staging = cache_root / f"staging-{ver_id.hex}"
    build_corpus([TextDocument(str(ver_id), text)], staging, encoder=_Encoder(), max_tokens=48)
    manifest_path = staging / "manifest.json"
    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest_data["document_version_id"] = str(ver_id)
    manifest_path.write_text(json.dumps(manifest_data, sort_keys=True), encoding="utf-8")
    ref = store.upload(
        staging, generation_id=str(gen_id), document_version_id=str(ver_id), attempt_id="a1"
    )
    qdrant.upload(staging, generation_id=gen_id)
    hydrated = store.hydrate_to_cache(ref, cache_root)
    shutil.rmtree(staging, ignore_errors=True)

    with db.SessionLocal.begin() as session:
        if session.get(RetrievalGeneration, gen_id) is None:
            session.add(
                RetrievalGeneration(
                    id=gen_id, name=gen_name, status="ACTIVE", configuration={"encoder": "test"}
                )
            )
            session.flush()
        run_row = DocumentIndexingRun(
            id=uuid4(),
            generation_id=gen_id,
            document_version_id=ver_id,
            canonical_sha256=src_sha,
            indexing_identity={"chunk": "v10"},
            indexing_identity_hash="b" * 64,
            status=IndexingRunStatus.VERIFIED.value,
            artifact_prefix=ref.prefix,
            manifest_key=ref.manifest_key,
            manifest_sha256=ref.manifest_sha256,
            qdrant_collection=collection_name(gen_id),
        )
        session.add(run_row)
        session.flush()
        ret = publish_generation(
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
    return doc_id, ver_id, gen_id, ref, ret


def test_e2e_delete_endpoint_cleans_s3_qdrant_cache_and_runs_and_deferred_worker_purge(
    sqlite_db, tmp_path
):
    fake_s3 = _FakeS3()
    qdrant_client = QdrantClient(":memory:")
    qdrant = QdrantCorpusIndex(qdrant_client)
    cache_root = tmp_path / "cache"
    cache_root.mkdir()
    store = S3CorpusStore(S3Storage("lumi-ai-index", client=fake_s3))

    _, ver_id, gen_id, ref, ret = _seed_indexed_version(sqlite_db, store, qdrant, cache_root)
    assert any(k.startswith(ref.prefix) for _, k in fake_s3.objects)
    assert qdrant_client.count(collection_name(gen_id), exact=True).count > 0
    assert (cache_root / "bundles" / ref.manifest_sha256).is_dir()

    settings = Settings(
        ai_environment="local_dev",
        document_mode="local_dev",
        ai_internal_service_secret="ops-internal-secret",
        ai_storage_mode="s3",
        ai_s3_bucket="lumi-ai-index",
        ai_s3_access_key="ai-rw",
        ai_s3_secret_key="change-me-local",
        ai_qdrant_url="http://127.0.0.1:6333",
        ai_bundle_cache_root=cache_root,
        ai_index_root=cache_root,
    )
    app = create_app(settings, local_document=LocalDevDocumentClient({}, {}))
    with TestClient(app) as client:
        runtime = RagRuntime(settings, database=sqlite_db, process_role="worker")
        runtime._corpus_store = store
        runtime._qdrant_index = qdrant
        runtime.store_retriever(gen_id, ret)
        app.state.database = sqlite_db
        app.state.runtime = runtime

        assert client.post(f"/internal/v1/document-versions/{ver_id}/index/delete").status_code == 401
        resp = client.post(
            f"/internal/v1/document-versions/{ver_id}/index/delete",
            headers={"X-Service-Key": "ops-internal-secret"},
        )
        assert resp.status_code == 204
        # Idempotent retry succeeds cleanly.
        assert (
            client.post(
                f"/internal/v1/document-versions/{ver_id}/index/delete",
                headers={"X-Service-Key": "ops-internal-secret"},
            ).status_code
            == 204
        )
        assert runtime.cached_retriever(gen_id) is None
        assert qdrant_client.count(collection_name(gen_id), exact=True).count == 0
        runtime._qdrant_index = None  # Keep in-memory QdrantClient open for deferred purge assertions below.

    assert not any(k.startswith(ref.prefix) for _, k in fake_s3.objects)
    assert not (cache_root / "bundles" / ref.manifest_sha256).exists()
    with sqlite_db.SessionLocal() as session:
        run = session.scalar(select(DocumentIndexingRun).where(DocumentIndexingRun.document_version_id == ver_id))
        assert run.status == IndexingRunStatus.DELETED.value
        assert run.artifact_prefix is None
        assert session.get(IndexedDocumentVersion, ver_id).error_code == "DOCUMENT_DELETED"

    # Also verify read-only API delete defers S3 object deletion cleanly to worker purge.
    _, ver2, gen2, ref2, _ = _seed_indexed_version(
        sqlite_db, store, qdrant, cache_root, generation_id=gen_id, gen_name="G1"
    )
    ro_store = S3CorpusStore(
        S3Storage("lumi-ai-index", client=fake_s3, read_only=True, capabilities={"read", "list"})
    )
    ro_runtime = RagRuntime(settings, database=sqlite_db, process_role="api")
    ro_runtime._corpus_store = ro_store
    ro_runtime._qdrant_index = qdrant
    with sqlite_db.SessionLocal.begin() as session:
        summary = mark_version_deleted(session, ro_runtime, ver2)
    assert summary["s3_deferred"] == 1
    assert any(k.startswith(ref2.prefix) for _, k in fake_s3.objects)

    worker_runtime = RagRuntime(settings, database=sqlite_db, process_role="worker")
    worker_runtime._corpus_store = store
    worker_runtime._qdrant_index = qdrant
    asyncio.run(run_index_step(sqlite_db, worker_runtime, LocalDevDocumentClient({}, {}), uuid4().hex))
    assert not any(k.startswith(ref2.prefix) for _, k in fake_s3.objects)
    assert qdrant_client.count(collection_name(gen2), exact=True).count == 0


def test_ai_reconciler_two_pass_grace_dry_run_and_missing_artifacts(sqlite_db, tmp_path):
    fake_s3 = _FakeS3()
    qdrant_client = QdrantClient(":memory:")
    qdrant = QdrantCorpusIndex(qdrant_client)
    cache_root = tmp_path / "cache"
    cache_root.mkdir()
    store = S3CorpusStore(S3Storage("lumi-ai-index", client=fake_s3))

    _, _, gen_active, _, _ = _seed_indexed_version(sqlite_db, store, qdrant, cache_root)

    # Retired generation past 24h + stale Qdrant collection + orphan S3 file.
    retired_id = uuid4()
    old_time = datetime.now(UTC) - timedelta(hours=30)
    with sqlite_db.SessionLocal.begin() as session:
        session.add(
            RetrievalGeneration(
                id=retired_id,
                name="G-old",
                status=GenerationStatus.RETIRED.value,
                configuration={"encoder": "old"},
                updated_at=old_time,
            )
        )
    qdrant.ensure_collection(generation_id=retired_id, dimension=4)

    fake_s3.now = old_time
    orphan_key = f"ai/corpora/{uuid4()}/{uuid4()}/a1/orphan.json"
    store.storage.put_bytes(orphan_key, b'{"orphan":true}')
    fake_s3.now = datetime.now(UTC)

    clock = [fake_s3.now.timestamp()]
    seen: dict[str, float] = {}
    reconciler = AiArtifactReconciler(
        sqlite_db,
        storage=store.storage,
        qdrant_index=qdrant,
        grace_seconds=86400.0,
        now_fn=lambda: clock[0],
    )

    # Pass 1 (dry-run default): detects orphans, deletes nothing.
    pass1 = reconciler.reconcile(seen_orphans=seen)
    assert pass1["dry_run"] is True
    assert orphan_key in pass1["orphan_s3_keys"]
    assert collection_name(retired_id) in pass1["orphan_qdrant_collections"]
    assert collection_name(gen_active) not in pass1["orphan_qdrant_collections"]
    assert pass1["deleted_s3_keys"] == []

    # Before 24h pass age even with dry_run=False -> still protected.
    clock[0] += 3600.0
    too_soon = reconciler.reconcile(dry_run=False, seen_orphans=seen)
    assert too_soon["deleted_s3_keys"] == []
    assert too_soon["deleted_qdrant_collections"] == []

    # After 24h pass age with dry_run=False -> orphan S3 key + retired Qdrant removed; ACTIVE kept!
    clock[0] += 90000.0
    applied = reconciler.reconcile(dry_run=False, seen_orphans=seen)
    assert orphan_key in applied["deleted_s3_keys"]
    assert collection_name(retired_id) in applied["deleted_qdrant_collections"]
    assert not qdrant_client.collection_exists(collection_name(retired_id))
    assert qdrant_client.collection_exists(collection_name(gen_active))

    # Delete a referenced manifest to verify missing_artifacts detection and CLI non-zero exit.
    active_run = sqlite_db.SessionLocal().scalar(
        select(DocumentIndexingRun).where(DocumentIndexingRun.generation_id == gen_active)
    )
    fake_s3.objects.pop(("lumi-ai-index", active_run.manifest_key))
    code, cli_res = run_reconcile_cli([], database=sqlite_db, storage=store.storage, qdrant_index=qdrant)
    assert code == 1
    assert active_run.manifest_key in cli_res["missing_artifacts"]

    # Worker run_index_gc integrates AiArtifactReconciler cleanly on S3/Qdrant runtimes.
    gc_settings = Settings(
        ai_environment="local_dev",
        ai_storage_mode="s3",
        ai_s3_bucket="lumi-ai-index",
        ai_s3_access_key="ai-rw",
        ai_s3_secret_key="change-me-local",
        ai_index_root=cache_root,
        ai_bundle_cache_root=cache_root,
        ai_qdrant_url="http://127.0.0.1:6333",
        ai_index_gc_grace_seconds=600,
    )
    gc_runtime = RagRuntime(gc_settings, database=sqlite_db, process_role="worker")
    gc_runtime._corpus_store = store
    gc_runtime._qdrant_index = qdrant
    asyncio.run(run_index_gc(sqlite_db, gc_runtime, now=clock[0]))
    assert gc_runtime.metrics.snapshot()["gauges"]["missing_artifacts"] >= 1.0


def test_metrics_prom_and_alerts_auth_firing_and_zero_pii(sqlite_db, tmp_path):
    ver_id, user_id, class_id, school_id = uuid4(), uuid4(), uuid4(), uuid4()
    secret_question = "Học sinh Nguyễn Văn A hỏi về bài kiểm tra riêng"
    with sqlite_db.SessionLocal.begin() as session:
        gen = RetrievalGeneration(id=uuid4(), name="G1", status="ACTIVE", configuration={})
        session.add(gen)
        session.flush()
        session.add(
            DocumentIndexingRun(
                id=uuid4(),
                generation_id=gen.id,
                document_version_id=ver_id,
                canonical_sha256="c" * 64,
                indexing_identity={"chunk": "v10"},
                indexing_identity_hash="d" * 64,
                status=IndexingRunStatus.FAILED.value,
                error_code="INDEX_BUILD_FAILED",
            )
        )
        session.add(
            IndexedDocumentVersion(
                document_version_id=ver_id,
                document_id=uuid4(),
                status=IndexStatus.FAILED,
                source_sha256="c" * 64,
                error_code="INDEX_BUILD_FAILED",
                build_requested_at=datetime.now(UTC) - timedelta(seconds=600),
            )
        )
        conv = Conversation(
            user_id=user_id,
            class_id=class_id,
            school_id=school_id,
            title="Private",
            default_mode=TutorMode.QUICK_QA,
        )
        session.add(conv)
        session.flush()
        session.add(
            Message(
                conversation_id=conv.id,
                mode=TutorMode.QUICK_QA,
                role=MessageRole.USER,
                status=MessageStatus.COMPLETED,
                content=secret_question,
            )
        )

    settings = Settings(
        ai_environment="local_dev",
        document_mode="local_dev",
        ai_internal_service_secret="metrics-secret",
    )
    app = create_app(settings, local_document=LocalDevDocumentClient({}, {}))
    with TestClient(app) as client:
        runtime = RagRuntime(settings, database=sqlite_db, process_role="api")
        runtime.metrics.record_event("lease_reclaimed")
        runtime.metrics.record_event("index_retry_scheduled", stage="index_build", seconds=2.5)
        runtime.metrics.set_gauge("missing_artifacts", 1)
        for _ in range(5):
            runtime._embedding_circuit_breaker.record_failure()
        app.state.database = sqlite_db
        app.state.runtime = runtime

        assert client.get("/metrics.prom").status_code == 401
        assert client.get("/alerts", headers={"X-Service-Key": "wrong"}).status_code == 401

        prom_resp = client.get("/metrics.prom", headers={"X-Service-Key": "metrics-secret"})
        assert prom_resp.status_code == 200
        text = prom_resp.text
        assert "rag_oldest_queued_seconds" in text
        assert "rag_missing_artifacts 1.000000" in text
        assert "rag_index_coverage 0.000000" in text
        assert 'rag_circuit_breaker_open{component="embedding"} 1' in text

        alerts_resp = client.get("/alerts", headers={"X-Service-Key": "metrics-secret"})
        assert alerts_resp.status_code == 200
        payload = alerts_resp.json()
        codes = {a["code"] for a in payload["alerts"]}
        assert {
            "QUEUE_AGE",
            "LEASE_EXPIRY",
            "RETRY_STORM",
            "MISSING_ARTIFACTS",
            "INCOMPLETE_COVERAGE",
            "CIRCUIT_BREAKER_OPEN",
        } <= codes
        assert payload["scaling_advisory"]["automatic_action"] is False

        dumped = text + json.dumps(payload)
        for sensitive in (str(user_id), str(class_id), str(school_id), secret_question):
            assert sensitive not in dumped


def test_rollout_cli_gates_and_ai_backup_restore_drill(sqlite_db, tmp_path):
    ver_id = uuid4()
    identity = {"chunk": "v10"}
    expected_key = IndexingKey(str(ver_id), "e" * 64, identity)
    expected_file = tmp_path / "expected.json"
    expected_file.write_text(
        json.dumps(
            [
                {
                    "document_version_id": str(ver_id),
                    "canonical_sha256": expected_key.canonical_sha256,
                    "indexing_identity": identity,
                }
            ]
        ),
        encoding="utf-8",
    )

    code, g1 = run_rollout_cli(["prepare", "--name", "G1"], database=sqlite_db)
    assert code == 0
    g1_id = g1["generation_id"]

    # Activate fails before version is VERIFIED.
    code, fail_res = run_rollout_cli(
        ["activate", "--generation-id", g1_id, "--expected-file", str(expected_file)],
        database=sqlite_db,
    )
    assert code == 2
    assert "coverage" in fail_res["error"]

    repo = IndexingRunRepository(sqlite_db.SessionLocal)
    attempt = uuid4()
    run = repo.start_indexing(g1_id, expected_key, attempt_token=attempt)["run"]
    repo.complete_indexing(
        run["id"],
        attempt,
        artifact_manifest_key=f"ai/corpora/{g1_id}/{ver_id}/a1/manifest.json",
        artifact_manifest_sha256="f" * 64,
    )

    bad_parity = tmp_path / "bad_parity.json"
    bad_parity.write_text(json.dumps({"passed": False, "mean_overlap": 0.4}), encoding="utf-8")
    code, _ = run_rollout_cli(
        [
            "activate",
            "--generation-id",
            g1_id,
            "--expected-file",
            str(expected_file),
            "--parity-file",
            str(bad_parity),
        ],
        database=sqlite_db,
    )
    assert code == 2

    code, _ = run_rollout_cli(
        ["activate", "--generation-id", g1_id, "--expected-file", str(expected_file)],
        database=sqlite_db,
    )
    assert code == 0

    code, stat = run_rollout_cli(["status"], database=sqlite_db)
    assert code == 0
    assert stat["active_generation"]["id"] == g1_id
    assert stat["status_counts"]["VERIFIED"] == 1

    # Add TutorConfigRow + Conversation (to ensure chats are excluded from metadata backup).
    with sqlite_db.SessionLocal.begin() as session:
        session.add(
            TutorConfigRow(
                class_id=uuid4(),
                school_id=uuid4(),
                allow_general_knowledge=False,
                hint_reveal_after=3,
                allow_solution_reveal=False,
                guidance_level="balanced",
                max_answer_words=150,
                updated_by=uuid4(),
            )
        )
        conv = Conversation(
            user_id=uuid4(),
            class_id=uuid4(),
            school_id=uuid4(),
            title="Private Chat",
            default_mode=TutorMode.QUICK_QA,
        )
        session.add(conv)
        session.flush()
        session.add(
            Message(
                conversation_id=conv.id,
                mode=TutorMode.QUICK_QA,
                role=MessageRole.USER,
                status=MessageStatus.COMPLETED,
                content="private message content must not be backed up",
            )
        )

    backup_svc = AiMetadataBackupService(sqlite_db)
    manifest = backup_svc.create_backup(tmp_path / "backups")
    assert manifest["contains_secrets"] is False
    backup_dir = tmp_path / "backups" / manifest["backup_id"]
    assert AiMetadataBackupService.verify_backup(backup_dir)["backup_id"] == manifest["backup_id"]
    assert "private message content" not in (backup_dir / "manifest.json").read_text("utf-8")

    # Restore into fresh empty DB succeeds; non-empty target or wrong ID refuses.
    fresh_engine = create_engine(
        f"sqlite:///{tmp_path / 'fresh.sqlite'}",
        execution_options={"schema_translate_map": {"ai": None}},
    )
    create_sqlite_schema(fresh_engine)
    fresh_db = type(sqlite_db)(
        engine=fresh_engine,
        SessionLocal=sessionmaker(bind=fresh_engine, autoflush=False, expire_on_commit=False),
    )
    try:
        with pytest.raises(ValueError, match="confirm_backup_id"):
            AiMetadataBackupService.restore_metadata(
                backup_dir, fresh_db, confirm_backup_id=str(uuid4())
            )
        restored = AiMetadataBackupService.restore_metadata(
            backup_dir, fresh_db, confirm_backup_id=manifest["backup_id"]
        )
        assert restored["restored"]["retrieval_generations"] == 1
        assert restored["restored"]["document_indexing_runs"] == 1
        assert restored["restored"]["tutor_configs"] == 1

        with pytest.raises(RuntimeError, match="not empty"):
            AiMetadataBackupService.restore_metadata(
                backup_dir, fresh_db, confirm_backup_id=manifest["backup_id"]
            )
    finally:
        fresh_engine.dispose()


def test_init_ai_db_script_uses_lf_and_splits_runtime_role():
    init_path = Path(__file__).resolve().parents[1] / "docker" / "init-ai-db.sh"
    raw = init_path.read_bytes()
    assert b"\r" not in raw
    text = raw.decode("utf-8")
    assert "REVOKE CREATE ON SCHEMA ai FROM %I" in text
    assert "REVOKE UPDATE, DELETE ON TABLE ai.generation_provenance FROM %I" in text
    assert "AI_DB_RUNTIME_USER" in text
