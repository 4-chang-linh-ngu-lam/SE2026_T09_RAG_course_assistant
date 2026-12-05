from __future__ import annotations

from datetime import UTC, datetime, timedelta

from services.rag.ingestion.reconcile import ArtifactReconciler
from services.rag.tests.test_document_rag_pipeline import MARKDOWN, make_pipeline


def test_reconciler_only_deletes_old_unreferenced_objects(tmp_path):
    pipeline, documents, indexer, client, _ = make_pipeline(tmp_path)
    result = pipeline.upload("lesson.md", MARKDOWN.encode())
    now = datetime.now(UTC)
    client.last_modified = {key: now for _, key in client.objects}
    pipeline.artifacts.storage.put_bytes("documents/orphan/old.json", b"{}")
    pipeline.artifacts.storage.put_bytes("documents/orphan/recent.json", b"{}")
    pipeline.artifacts.storage.put_bytes("HoangMinhQuang_1_report.pdf", b"user-owned")
    client.last_modified.update(
        {
            "documents/orphan/old.json": now - timedelta(hours=2),
            "documents/orphan/recent.json": now,
            "HoangMinhQuang_1_report.pdf": now - timedelta(hours=2),
        }
    )
    reconciler = ArtifactReconciler(
        pipeline.artifacts.storage, documents, indexer.repository, grace_seconds=3600
    )

    report = reconciler.scan(now=now)

    assert report["orphans"] == ["documents/orphan/old.json"]
    assert report["missing_artifacts"] == []
    applied = reconciler.reconcile(dry_run=False, now=now)
    assert applied["deleted"] == ["documents/orphan/old.json"]
    assert ("rag-test", "documents/orphan/recent.json") in client.objects
    assert ("rag-test", "HoangMinhQuang_1_report.pdf") in client.objects
    active = documents.active_version(result["document_id"])
    assert ("rag-test", active["raw_object_key"]) in client.objects
    assert ("rag-test", active["canonical_manifest_key"]) in client.objects


def test_missing_referenced_manifest_is_reported_not_cleaned(tmp_path):
    pipeline, documents, indexer, client, _ = make_pipeline(tmp_path)
    result = pipeline.upload("lesson.md", MARKDOWN.encode())
    now = datetime.now(UTC)
    client.last_modified = {key: now for _, key in client.objects}
    active = documents.active_version(result["document_id"])
    manifest_key = active["canonical_manifest_key"]
    pipeline.artifacts.storage.delete(manifest_key)
    reconciler = ArtifactReconciler(
        pipeline.artifacts.storage, documents, indexer.repository, grace_seconds=3600
    )

    report = reconciler.reconcile(dry_run=False, now=now)

    assert report["missing_artifacts"] == [manifest_key]
    assert report["deleted"] == []


def test_deleted_lineage_is_not_reported_as_missing(tmp_path):
    pipeline, documents, indexer, _, _ = make_pipeline(tmp_path)
    result = pipeline.upload("lesson.md", MARKDOWN.encode())
    active = documents.active_version(result["document_id"])
    documents.versions[active["id"]]["status"] = "DELETED"
    indexer.repository.mark_deleted([str(active["id"])])
    pipeline.artifacts.storage.delete(active["raw_object_key"])
    pipeline.artifacts.storage.delete(active["canonical_manifest_key"])
    for run in indexer.repository.artifact_references():
        pipeline.artifacts.storage.delete(run["artifact_manifest_key"])
    reconciler = ArtifactReconciler(
        pipeline.artifacts.storage, documents, indexer.repository, grace_seconds=3600
    )

    report = reconciler.scan()

    assert report["missing_artifacts"] == []
