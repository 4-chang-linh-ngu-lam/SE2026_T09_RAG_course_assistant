"""Restore a backup into explicit disposable targets and verify derived state."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
import uuid

from qdrant_client import QdrantClient
from sqlalchemy import create_engine

from services.document.metadata import PostgresDocumentRepository

from ..indexing.metadata import PostgresIndexingRepository
from ..indexing.qdrant_store import QdrantCorpusIndex
from ..worker.secret_loader import runtime_secret
from .backup import SystemBackupService
from .backup_cli import _storage
from .cli import DeterministicTestEncoder
from .database_dump import database_identity, restore_schema
from .reconcile import ArtifactReconciler
from .restore import QdrantRecoveryService


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--backup-id", required=True, type=uuid.UUID)
    parser.add_argument("--confirm-backup-id", required=True, type=uuid.UUID)
    parser.add_argument("--allow-test-encoder", action="store_true")
    args = parser.parse_args()
    if args.backup_id != args.confirm_backup_id:
        raise ValueError("backup confirmation does not match")
    if not args.allow_test_encoder:
        raise ValueError("a versioned production encoder adapter is required")

    started = time.perf_counter()
    document_url = runtime_secret("RESTORE_DOCUMENT_DATABASE_URL")
    rag_url = runtime_secret("RESTORE_RAG_DATABASE_URL")
    if database_identity(document_url) != database_identity(rag_url):
        raise ValueError("Document and RAG restore targets must share one database")
    for active_name in ("DOCUMENT_DATABASE_URL", "RAG_DATABASE_URL"):
        active_url = runtime_secret(active_name)
        if active_url and database_identity(document_url) == database_identity(
            active_url
        ):
            raise ValueError("restore target must differ from the active database")
    target_bucket = os.environ["RESTORE_S3_BUCKET"]
    if target_bucket in {
        os.environ["RAG_S3_BUCKET"],
        os.environ["RAG_BACKUP_S3_BUCKET"],
    }:
        raise ValueError("restore bucket must differ from active and backup buckets")
    qdrant_url = os.environ["RESTORE_QDRANT_URL"].rstrip("/")
    if qdrant_url == os.environ.get("QDRANT_URL", "").rstrip("/"):
        raise ValueError("restore Qdrant endpoint must differ from the active endpoint")

    backup = SystemBackupService(
        _storage(os.environ["RAG_S3_BUCKET"]),
        _storage(os.environ["RAG_BACKUP_S3_BUCKET"], backup=True),
    )
    backup.manifest(args.backup_id)
    timings = {}
    with tempfile.TemporaryDirectory(prefix="lumi-restore-") as directory:
        stage = time.perf_counter()
        paths = backup.download_databases(args.backup_id, directory)
        restore_schema(document_url, "document_data", paths["document_data"])
        restore_schema(rag_url, "rag_data", paths["rag_data"])
        timings["database_seconds"] = time.perf_counter() - stage

    document_engine = create_engine(document_url)
    rag_engine = create_engine(rag_url)
    qdrant = QdrantClient(
        url=qdrant_url, api_key=runtime_secret("RESTORE_QDRANT_API_KEY")
    )
    try:
        documents = PostgresDocumentRepository(document_engine)
        indexing = PostgresIndexingRepository(rag_engine)
        target = _storage(target_bucket, restore=True)
        stage = time.perf_counter()
        objects = backup.restore_objects(args.backup_id, target)
        timings["objects_seconds"] = time.perf_counter() - stage
        reconciliation = ArtifactReconciler(target, documents, indexing).scan()
        if reconciliation["missing_artifacts"]:
            raise RuntimeError("restored metadata has missing artifacts")

        stage = time.perf_counter()
        qdrant_report = QdrantRecoveryService(
            documents,
            indexing,
            target,
            QdrantCorpusIndex(qdrant),
            DeterministicTestEncoder(),
            os.path.join(tempfile.gettempdir(), "lumi-qdrant-recovery"),
        ).rebuild_from_canonical()
        timings["qdrant_seconds"] = time.perf_counter() - stage
    finally:
        qdrant.close()
        document_engine.dispose()
        rag_engine.dispose()
    timings["total_seconds"] = time.perf_counter() - started
    print(
        json.dumps(
            {
                "backup_id": str(args.backup_id),
                "objects": objects["objects"],
                "object_bytes": objects["bytes"],
                "qdrant_runs": qdrant_report["runs"],
                "qdrant_points": qdrant_report["points"],
                "active_versions": qdrant_report["active_versions"],
                "retrieval_verified_runs": qdrant_report["retrieval_verified_runs"],
                "semantic_quality": qdrant_report["semantic_quality"],
                "missing_artifacts": reconciliation["missing_artifacts"],
                "orphans": reconciliation["orphans"],
                "timings": timings,
                "rpo_rto_approved": False,
            }
        )
    )


if __name__ == "__main__":
    main()
