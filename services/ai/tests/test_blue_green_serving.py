"""Blue/green serving: per-version generation, served-version gate, re-pointing, GC guards."""

from __future__ import annotations

from uuid import UUID, uuid4

from qdrant_client import QdrantClient
from qdrant_client.http import models
from rag.contracts.indexing import IndexingKey
from rag.indexing.qdrant_store import QdrantCorpusIndex, collection_name

from app.modules.indexing.generations import IndexingRunRepository
from app.modules.indexing.models import (
    GenerationStatus,
    IndexedDocumentVersion,
    IndexStatus,
    RetrievalGeneration,
)
from app.modules.indexing.reconcile import AiArtifactReconciler
from app.modules.indexing.rollout_cli import run_cli as run_rollout_cli

IDENTITY = {"chunking": "idp-text-chunking-10"}


def _verified_run(repo: IndexingRunRepository, gid: str, vid: UUID, sha: str) -> dict:
    key = IndexingKey(str(vid), sha, IDENTITY)
    attempt = uuid4()
    run = repo.start_indexing(gid, key, attempt_token=attempt)["run"]
    return repo.complete_indexing(
        run["id"],
        attempt,
        artifact_manifest_key=f"ai/corpora/{gid}/{vid}/{attempt}/manifest.json",
        artifact_manifest_sha256="f" * 64,
    )


def _serve(sqlite_db, vid: UUID, run: dict) -> UUID:
    corpus_gen = uuid4()
    with sqlite_db.SessionLocal.begin() as session:
        session.add(
            IndexedDocumentVersion(
                document_version_id=vid,
                document_id=uuid4(),
                corpus_generation_id=corpus_gen,
                indexing_run_id=UUID(run["id"]),
                storage_backend="s3",
                artifact_manifest_key=run["manifest_key"],
                artifact_manifest_sha256=run["manifest_sha256"],
                source_sha256="a" * 64,
                status=IndexStatus.READY,
            )
        )
    return corpus_gen


def test_switch_gate_uses_served_versions_and_repoints_on_activate_and_rollback(sqlite_db):
    repo = IndexingRunRepository(sqlite_db.SessionLocal)
    g1 = repo.ensure_active_generation("G1")["id"]
    v1, v2 = uuid4(), uuid4()
    run1 = _verified_run(repo, g1, v1, "1" * 64)
    old_corpus_gen = _serve(sqlite_db, v1, run1)

    code, prep = run_rollout_cli(["prepare", "--name", "G2"], database=sqlite_db)
    assert code == 0
    g2 = prep["generation_id"]
    # Target indexed something, but not the served v1: the gate must fail
    # (it used to read the expected list from the target itself and pass).
    _verified_run(repo, g2, v2, "2" * 64)
    code, res = run_rollout_cli(["activate", "--generation-id", g2], database=sqlite_db)
    assert code == 2 and "coverage" in res["error"]
    assert repo.version_generations([v1]) == {str(v1): g1}

    code, res = run_rollout_cli(["backfill", "--generation-id", g2], database=sqlite_db)
    assert code == 0 and res["queued"] == 1
    with sqlite_db.SessionLocal() as session:
        row = session.get(IndexedDocumentVersion, v1)
        assert row.status == IndexStatus.READY and row.build_requested_at is not None

    run1_g2 = _verified_run(repo, g2, v1, "1" * 64)
    code, res = run_rollout_cli(["activate", "--generation-id", g2], database=sqlite_db)
    assert code == 0, res
    with sqlite_db.SessionLocal() as session:
        row = session.get(IndexedDocumentVersion, v1)
        assert str(row.indexing_run_id) == run1_g2["id"]
        assert row.artifact_manifest_key == run1_g2["manifest_key"]
        assert row.corpus_generation_id != old_corpus_gen
    assert repo.version_generations([v1]) == {str(v1): g2}
    assert repo.served_generation_ids() == {g2}

    code, res = run_rollout_cli(["rollback", "--generation-id", g1], database=sqlite_db)
    assert code == 0, res
    assert repo.version_generations([v1]) == {str(v1): g1}
    # G2 is RETIRED now but G1 serves: contracting G1 is refused once it is retired again.
    code, res = run_rollout_cli(["activate", "--generation-id", g2], database=sqlite_db)
    assert code == 0
    code, res = run_rollout_cli(
        ["contract", "--generation-id", g1, "--grace-seconds", "0"], database=sqlite_db
    )
    assert code == 0 and res["eligible"] is True


def test_contract_refuses_generation_that_still_serves_a_version(sqlite_db):
    repo = IndexingRunRepository(sqlite_db.SessionLocal)
    g1 = repo.ensure_active_generation("G1")["id"]
    v1 = uuid4()
    _serve(sqlite_db, v1, _verified_run(repo, g1, v1, "1" * 64))
    g2 = repo.create_generation("G2")["id"]
    # G2 made ACTIVE without covering v1 (as an operator --expected-file allows).
    with sqlite_db.SessionLocal.begin() as session:
        session.get(RetrievalGeneration, UUID(g1)).status = GenerationStatus.RETIRED
        session.flush()  # one ACTIVE at a time: retire G1 before activating G2
        session.get(RetrievalGeneration, UUID(g2)).status = GenerationStatus.ACTIVE
    code, res = run_rollout_cli(
        ["contract", "--generation-id", g1, "--grace-seconds", "0", "--apply"],
        database=sqlite_db,
    )
    assert code == 2 and "serves" in res["error"]


def test_reconciler_keeps_served_retired_collection_and_drops_deleted_version_points(
    sqlite_db,
):
    repo = IndexingRunRepository(sqlite_db.SessionLocal)
    g1 = repo.ensure_active_generation("G1")["id"]
    served, deleted = uuid4(), uuid4()
    _serve(sqlite_db, served, _verified_run(repo, g1, served, "1" * 64))
    _verified_run(repo, g1, deleted, "2" * 64)
    repo.mark_deleted([deleted])
    with sqlite_db.SessionLocal.begin() as session:
        session.get(RetrievalGeneration, UUID(g1)).status = GenerationStatus.RETIRED

    client = QdrantClient(":memory:")
    col = collection_name(g1)
    client.create_collection(
        collection_name=col,
        vectors_config=models.VectorParams(size=2, distance=models.Distance.COSINE),
    )
    client.upsert(
        collection_name=col,
        points=[
            models.PointStruct(
                id=str(uuid4()),
                vector=[1.0, 0.0],
                payload={"document_version_id": str(vid), "chunk_id": f"c-{vid}"},
            )
            for vid in (served, deleted)
        ],
        wait=True,
    )
    reconciler = AiArtifactReconciler(
        sqlite_db, qdrant_index=QdrantCorpusIndex(client), grace_seconds=0
    )
    report = reconciler.scan()
    assert report["orphan_qdrant_collections"] == []
    assert report["orphan_version_points"] == [(g1, str(deleted))]

    result = reconciler.reconcile(dry_run=False, seen_orphans={})
    assert result["deleted_qdrant_collections"] == []
    assert result["deleted_version_points"] == 1
    assert client.collection_exists(col)
    remaining = {
        point.payload["document_version_id"]
        for point in client.scroll(collection_name=col, limit=10)[0]
    }
    assert remaining == {str(served)}
