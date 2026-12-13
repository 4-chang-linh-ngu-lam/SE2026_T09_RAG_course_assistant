"""Run a bounded synthetic ingestion benchmark and report SLO/cost metrics."""

from __future__ import annotations

import argparse
import json
import os
import uuid
from pathlib import Path

from qdrant_client import QdrantClient
from sqlalchemy import create_engine, delete

from services.document.metadata import Document as DocumentRow
from services.document.metadata import DocumentVersion, PostgresDocumentRepository
from services.document.object_store import DocumentArtifactStore
from services.rag.indexing.artifact_store import S3CorpusStore
from services.rag.indexing.metadata import (
    DocumentIndexingRun,
    PostgresIndexingRepository,
    RetrievalGeneration,
)
from services.rag.indexing.persistent import PersistentCorpusIndexer
from services.rag.indexing.qdrant_store import QdrantCorpusIndex, collection_name
from services.rag.ingestion.benchmark import BenchmarkRunner
from services.rag.ingestion.cli import DeterministicTestEncoder
from services.rag.ingestion.pipeline import DocumentRagPipeline
from services.rag.storage.s3 import S3Storage


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--documents", type=int, default=2)
    parser.add_argument("--paragraphs", type=int, default=20)
    parser.add_argument("--max-tokens", type=int, default=40)
    parser.add_argument("--work-root", default=".pytest_cache/rag-benchmark")
    parser.add_argument("--slo-seconds", type=float, default=None)
    parser.add_argument("--compute-cost-per-second-usd", type=float, default=None)
    parser.add_argument("--storage-cost-per-gb-month-usd", type=float, default=None)
    args = parser.parse_args()
    if args.documents < 1 or args.paragraphs < 1:
        parser.error("documents and paragraphs must be positive")
    for name in ("DOCUMENT_DATABASE_URL", "RAG_DATABASE_URL", "RAG_S3_BUCKET"):
        if not os.environ.get(name):
            parser.error(f"{name} is required")
    storage_options = {
        "endpoint_url": os.environ.get("RAG_S3_ENDPOINT_URL"),
        "access_key_id": os.environ.get("RAG_S3_ACCESS_KEY"),
        "secret_access_key": os.environ.get("RAG_S3_SECRET_KEY"),
        "region_name": os.environ.get("RAG_S3_REGION", "us-east-1"),
    }
    bucket = os.environ["RAG_S3_BUCKET"]
    document_storage = S3Storage(bucket, key_prefix="documents", **storage_options)
    ai_storage = S3Storage(bucket, key_prefix="ai/corpora", **storage_options)
    qdrant = (
        QdrantClient(url=os.environ["QDRANT_URL"])
        if os.environ.get("QDRANT_URL")
        else None
    )
    document_engine = create_engine(os.environ["DOCUMENT_DATABASE_URL"])
    ai_engine = create_engine(os.environ["RAG_DATABASE_URL"])
    documents = PostgresDocumentRepository(document_engine)
    ai_repository = PostgresIndexingRepository(ai_engine)
    generation = ai_repository.create_generation(
        f"benchmark-{uuid.uuid4()}",
        {"encoder": DeterministicTestEncoder.identity, "semantic_quality": False},
    )
    generation_id = generation["id"]
    document_ids = [uuid.uuid4() for _ in range(args.documents)]
    payloads = [
        (
            f"benchmark-{index}.md",
            (
                "# Benchmark\n\n"
                + "\n\n".join(
                    f"Nội dung {index}: nước sôi ở 100 °C. "
                    * max(1, (position % 5) + 1)
                    for position in range(args.paragraphs)
                )
            ).encode(),
            document_ids[index],
        )
        for index in range(args.documents)
    ]
    try:
        pipeline = DocumentRagPipeline(
            documents=documents,
            artifacts=DocumentArtifactStore(document_storage),
            indexer=PersistentCorpusIndexer(
                S3CorpusStore(ai_storage),
                ai_repository,
                Path(args.work_root) / "indexing",
                qdrant_index=QdrantCorpusIndex(qdrant) if qdrant else None,
            ),
            encoder=DeterministicTestEncoder(),
            generation_id=generation_id,
            work_root=Path(args.work_root) / "ingestion",
            max_tokens=args.max_tokens,
        )
        report = BenchmarkRunner().run(
            pipeline,
            payloads,
            compute_cost_per_second_usd=args.compute_cost_per_second_usd,
            storage_cost_per_gb_month_usd=args.storage_cost_per_gb_month_usd,
            slo_seconds=args.slo_seconds,
        )
        report["generation_id"] = str(generation_id)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["slo"]["all_within_target"] is not False else 2
    finally:
        with document_engine.begin() as connection:
            connection.execute(
                delete(DocumentVersion).where(
                    DocumentVersion.document_id.in_(document_ids)
                )
            )
            connection.execute(
                delete(DocumentRow).where(DocumentRow.id.in_(document_ids))
            )
        with ai_engine.begin() as connection:
            connection.execute(
                delete(DocumentIndexingRun).where(
                    DocumentIndexingRun.generation_id == generation_id
                )
            )
            connection.execute(
                delete(RetrievalGeneration).where(
                    RetrievalGeneration.id == generation_id
                )
            )
        document_engine.dispose()
        ai_engine.dispose()
        for storage, prefixes in (
            (
                document_storage,
                [f"documents/{document_id}/" for document_id in document_ids],
            ),
            (ai_storage, [f"ai/corpora/{generation_id}/"]),
        ):
            for prefix in prefixes:
                for item in storage.list(prefix):
                    storage.delete(item["Key"])
        if qdrant:
            qdrant.delete_collection(collection_name(generation_id))
            qdrant.close()


if __name__ == "__main__":
    raise SystemExit(main())
