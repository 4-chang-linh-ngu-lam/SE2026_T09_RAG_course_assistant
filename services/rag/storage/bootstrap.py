"""Bounded service-scoped bucket initialization through the S3 contract."""

from __future__ import annotations

import os
import time
from collections.abc import Callable

from ..worker.secret_loader import runtime_secret
from .s3 import S3Storage


def _parse_buckets() -> list[str]:
    buckets_raw = os.environ.get("S3_BUCKETS")
    candidates: list[str] = []
    if isinstance(buckets_raw, str) and buckets_raw.strip():
        candidates.extend(part.strip() for part in buckets_raw.split(",") if part.strip())
    else:
        primary = os.environ.get("S3_BUCKET") or os.environ.get("RAG_S3_BUCKET")
        if primary and primary.strip():
            candidates.append(primary.strip())
        backup = os.environ.get("RAG_BACKUP_S3_BUCKET")
        if backup and backup.strip():
            candidates.append(backup.strip())
    deduped = list(dict.fromkeys(candidates))
    if not deduped:
        raise ValueError("at least one S3 bucket name is required (S3_BUCKETS or RAG_S3_BUCKET)")
    return deduped


def bootstrap_buckets(
    buckets: list[str],
    *,
    storage_factory: Callable[[str], S3Storage],
    max_attempts: int = 30,
    retry_sleep_seconds: float = 1.0,
) -> list[str]:
    if not buckets:
        raise ValueError("at least one S3 bucket name is required")
    if max_attempts < 1:
        raise ValueError("max_attempts must be >= 1")
    stores = [storage_factory(bucket) for bucket in buckets]
    for attempt in range(max_attempts):
        try:
            for store in stores:
                store.create_bucket()
            return [store.bucket for store in stores]
        except Exception:
            if attempt == max_attempts - 1:
                raise
            if retry_sleep_seconds > 0:
                time.sleep(retry_sleep_seconds)
    return []


def main() -> int:
    endpoint_url = os.environ.get("S3_ENDPOINT_URL") or os.environ.get("RAG_S3_ENDPOINT_URL")
    access_key_id = runtime_secret("S3_ACCESS_KEY") or runtime_secret("RAG_S3_ACCESS_KEY")
    secret_access_key = runtime_secret("S3_SECRET_KEY") or runtime_secret("RAG_S3_SECRET_KEY")
    region_name = os.environ.get("S3_REGION") or os.environ.get("RAG_S3_REGION", "us-east-1")
    buckets = _parse_buckets()

    def _make_storage(bucket: str) -> S3Storage:
        return S3Storage(
            bucket,
            endpoint_url=endpoint_url,
            access_key_id=access_key_id,
            secret_access_key=secret_access_key,
            region_name=region_name,
        )

    bootstrap_buckets(buckets, storage_factory=_make_storage)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
