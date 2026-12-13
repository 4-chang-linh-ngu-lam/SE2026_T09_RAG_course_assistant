"""Bounded local bucket initialization through the S3 contract."""

from __future__ import annotations

import os
import time

from ..worker.secret_loader import runtime_secret
from .s3 import S3Storage


def main() -> int:
    storage = S3Storage(
        os.environ["RAG_S3_BUCKET"],
        endpoint_url=os.environ.get("RAG_S3_ENDPOINT_URL"),
        access_key_id=runtime_secret("RAG_S3_ACCESS_KEY"),
        secret_access_key=runtime_secret("RAG_S3_SECRET_KEY"),
        region_name=os.environ.get("RAG_S3_REGION", "us-east-1"),
    )
    buckets = [storage]
    backup_bucket = os.environ.get("RAG_BACKUP_S3_BUCKET")
    if backup_bucket and backup_bucket != storage.bucket:
        buckets.append(
            S3Storage(
                backup_bucket,
                endpoint_url=os.environ.get("RAG_S3_ENDPOINT_URL"),
                access_key_id=runtime_secret("RAG_S3_ACCESS_KEY"),
                secret_access_key=runtime_secret("RAG_S3_SECRET_KEY"),
                region_name=os.environ.get("RAG_S3_REGION", "us-east-1"),
            )
        )
    for attempt in range(30):
        try:
            for bucket in buckets:
                bucket.create_bucket()
            return 0
        except Exception:
            if attempt == 29:
                raise
            time.sleep(1)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
