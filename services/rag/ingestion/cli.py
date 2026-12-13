"""Run the Document ingestion pipeline against an existing S3 object."""

from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import os
import uuid
from pathlib import Path
from typing import ClassVar

import numpy as np
from sqlalchemy import create_engine

from services.document.metadata import PostgresDocumentRepository
from services.document.object_store import DocumentArtifactStore
from services.rag.indexing.artifact_store import S3CorpusStore
from services.rag.indexing.metadata import PostgresIndexingRepository
from services.rag.indexing.persistent import PersistentCorpusIndexer
from services.rag.ingestion.pipeline import DocumentRagPipeline
from services.rag.storage.s3 import S3Storage


class Counter:
    identity: ClassVar[dict] = {"name": "infrastructure-test-counter", "unit": "tokens"}

    def count(self, value):
        return len(value.split()) + 2


class DeterministicTestEncoder:
    counter: ClassVar[Counter] = Counter()
    identity: ClassVar[dict] = {
        "name": "infrastructure-test-encoder",
        "dimension": 2,
        "passage_prefix": "",
        "query_prefix": "",
        "semantic_quality": False,
    }

    def encode(self, texts, *, role, batch_size=4, progress=None):
        rows = []
        for text in texts:
            value = float(
                int.from_bytes(hashlib.sha256(text.encode()).digest()[:2], "big") % 31
                + 1
            )
            norm = float(np.sqrt(1 + value * value))
            rows.append([1.0 / norm, value / norm])
        return np.asarray(rows, dtype=np.float32), {"items": len(texts)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("uri", help="s3://bucket/path/to/document.pdf")
    parser.add_argument("--document-id", default=None)
    parser.add_argument("--allow-test-encoder", action="store_true")
    parser.add_argument(
        "--work-root", default=os.environ.get("RAG_WORK_ROOT", ".pytest_cache/rag-work")
    )
    parser.add_argument("--max-tokens", type=int, default=384)
    args = parser.parse_args()
    if not args.allow_test_encoder:
        parser.error(
            "--allow-test-encoder is required: no semantic embedding provider is configured"
        )
    if not args.uri.startswith("s3://"):
        parser.error("uri must use s3://bucket/key")
    bucket, _, key = args.uri[5:].partition("/")
    if not bucket or not key:
        parser.error("uri must use s3://bucket/key")
    for name in ("DOCUMENT_DATABASE_URL", "RAG_DATABASE_URL"):
        if not os.environ.get(name):
            parser.error(f"{name} is required")
    storage_options = {
        "endpoint_url": os.environ.get("RAG_S3_ENDPOINT_URL"),
        "access_key_id": os.environ.get("RAG_S3_ACCESS_KEY"),
        "secret_access_key": os.environ.get("RAG_S3_SECRET_KEY"),
        "region_name": os.environ.get("RAG_S3_REGION", "us-east-1"),
    }
    input_storage = S3Storage(bucket, read_only=True, **storage_options)
    document_storage = S3Storage(bucket, key_prefix="documents", **storage_options)
    ai_storage = S3Storage(bucket, key_prefix="ai/corpora", **storage_options)
    document_engine = create_engine(os.environ["DOCUMENT_DATABASE_URL"])
    ai_engine = create_engine(os.environ["RAG_DATABASE_URL"])
    try:
        documents = PostgresDocumentRepository(document_engine)
        ai_repository = PostgresIndexingRepository(ai_engine)
        generation = ai_repository.create_generation(
            f"manual-{uuid.uuid4()}",
            {"encoder": DeterministicTestEncoder.identity, "semantic_quality": False},
        )
        generation_id = generation["id"]
        indexer = PersistentCorpusIndexer(
            S3CorpusStore(ai_storage), ai_repository, Path(args.work_root) / "indexing"
        )
        pipeline = DocumentRagPipeline(
            documents=documents,
            artifacts=DocumentArtifactStore(document_storage),
            indexer=indexer,
            encoder=DeterministicTestEncoder(),
            generation_id=generation_id,
            work_root=Path(args.work_root) / "ingestion",
            max_tokens=args.max_tokens,
        )
        body = input_storage.open(key)
        try:
            result = pipeline.upload_stream(
                key,
                body,
                document_id=args.document_id,
                media_type=mimetypes.guess_type(key)[0] or "application/octet-stream",
            )
        finally:
            close = getattr(body, "close", None)
            if callable(close):
                close()
        print(
            json.dumps(
                {
                    **result,
                    "generation_id": str(generation_id),
                    "semantic_quality": False,
                },
                default=str,
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0 if result["status"] == "PUBLISHED" else 2
    finally:
        document_engine.dispose()
        ai_engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
