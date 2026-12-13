"""Report or clean expired orphan artifacts without touching referenced data."""

from __future__ import annotations

import argparse
import json
import os

from sqlalchemy import create_engine

from services.document.metadata import PostgresDocumentRepository
from services.rag.indexing.metadata import PostgresIndexingRepository
from services.rag.ingestion.reconcile import ArtifactReconciler
from services.rag.storage.s3 import S3Storage
from services.rag.worker.audit import AuditService
from services.rag.worker.secret_loader import runtime_secret


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="delete reported orphans; default is dry-run",
    )
    parser.add_argument("--grace-seconds", type=int, default=86400)
    parser.add_argument("--grace-hours", type=float, default=None)
    args = parser.parse_args()
    for name in ("DOCUMENT_DATABASE_URL", "RAG_DATABASE_URL"):
        if not os.environ.get(name):
            parser.error(f"{name} is required")
    grace = (
        args.grace_seconds if args.grace_hours is None else int(args.grace_hours * 3600)
    )
    if grace < 0:
        parser.error("grace period cannot be negative")
    storage = S3Storage(
        os.environ["RAG_S3_BUCKET"],
        endpoint_url=os.environ.get("RAG_S3_ENDPOINT_URL"),
        access_key_id=runtime_secret("RAG_S3_ACCESS_KEY"),
        secret_access_key=runtime_secret("RAG_S3_SECRET_KEY"),
        region_name=os.environ.get("RAG_S3_REGION", "us-east-1"),
    )
    document_engine = create_engine(runtime_secret("DOCUMENT_DATABASE_URL"))
    ai_engine = create_engine(runtime_secret("RAG_DATABASE_URL"))
    try:
        reconciler = ArtifactReconciler(
            storage,
            PostgresDocumentRepository(document_engine),
            PostgresIndexingRepository(ai_engine),
            grace_seconds=grace,
        )
        report = reconciler.reconcile(dry_run=not args.apply)
        if args.apply:
            AuditService(document_engine).record(
                action="CLEANUP",
                outcome="FAILED" if report["missing_artifacts"] else "SUCCEEDED",
                actor_type="SYSTEM",
                details={
                    "orphans": len(report["orphans"]),
                    "missing_artifacts": len(report["missing_artifacts"]),
                    "objects": len(report["deleted"]),
                },
            )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1 if report["missing_artifacts"] else 0
    finally:
        document_engine.dispose()
        ai_engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
