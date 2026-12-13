"""Create a checksummed PostgreSQL and object-storage backup."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
import uuid
from pathlib import Path

from ..storage.s3 import S3Storage
from ..worker.secret_loader import runtime_secret
from .backup import SystemBackupService
from .database_dump import dump_schema


def _storage(bucket: str, *, backup: bool = False, restore: bool = False) -> S3Storage:
    prefix = "RESTORE_" if restore else ("RAG_BACKUP_" if backup else "RAG_")
    return S3Storage(
        bucket,
        endpoint_url=os.environ.get(f"{prefix}S3_ENDPOINT_URL")
        or os.environ.get("RAG_S3_ENDPOINT_URL"),
        access_key_id=runtime_secret(f"{prefix}S3_ACCESS_KEY")
        or runtime_secret("RAG_S3_ACCESS_KEY"),
        secret_access_key=runtime_secret(f"{prefix}S3_SECRET_KEY")
        or runtime_secret("RAG_S3_SECRET_KEY"),
        region_name=os.environ.get(f"{prefix}S3_REGION")
        or os.environ.get("RAG_S3_REGION", "us-east-1"),
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--backup-id", type=uuid.UUID)
    args = parser.parse_args()
    source_bucket = os.environ["RAG_S3_BUCKET"]
    backup_bucket = os.environ["RAG_BACKUP_S3_BUCKET"]
    if source_bucket == backup_bucket:
        raise ValueError("backup bucket must differ from the active bucket")
    started = time.perf_counter()
    source = _storage(source_bucket)
    destination = _storage(backup_bucket, backup=True)
    with tempfile.TemporaryDirectory(prefix="lumi-backup-") as directory:
        document_dump = Path(directory) / "document_data.dump"
        rag_dump = Path(directory) / "rag_data.dump"
        dump_schema(runtime_secret("DOCUMENT_DATABASE_URL"), "document_data", document_dump)
        dump_schema(runtime_secret("RAG_DATABASE_URL"), "rag_data", rag_dump)
        manifest = SystemBackupService(source, destination).create(
            {"document_data": document_dump, "rag_data": rag_dump},
            backup_id=args.backup_id,
        )
    source_endpoint = os.environ.get("RAG_S3_ENDPOINT_URL", "").rstrip("/")
    backup_endpoint = (
        os.environ.get("RAG_BACKUP_S3_ENDPOINT_URL") or source_endpoint
    ).rstrip("/")
    print(
        json.dumps(
            {
                "backup_id": manifest["backup_id"],
                "objects": len(manifest["objects"]),
                "object_bytes": sum(item["size"] for item in manifest["objects"]),
                "database_dumps": len(manifest["databases"]),
                "seconds": time.perf_counter() - started,
                "independent_storage_instance": bool(
                    backup_endpoint and backup_endpoint != source_endpoint
                ),
                "offsite_copy_verified": False,
            }
        )
    )


if __name__ == "__main__":
    main()
