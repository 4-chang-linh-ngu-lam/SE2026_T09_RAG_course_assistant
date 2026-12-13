from __future__ import annotations

import os
import uuid

import pytest

from services.rag.ingestion.rollout import GenerationRolloutService


@pytest.mark.integration
def test_shadow_canary_switch_contract_and_rollback(tmp_path):
    required = (
        "DOCUMENT_TEST_DATABASE_URL",
        "RAG_TEST_DATABASE_URL",
        "RAG_TEST_S3_ENDPOINT_URL",
        "QDRANT_URL",
    )
    if any(not os.environ.get(name) for name in required):
        pytest.skip("real rollout settings are not configured")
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
    from services.rag.ingestion.pipeline import DocumentRagPipeline
    from services.rag.storage.s3 import S3Storage
    from services.rag.tests.test_data_artifact_store import Encoder
    from services.rag.tests.test_document_rag_pipeline import MARKDOWN

    storage = S3Storage(
        os.environ["RAG_TEST_S3_BUCKET"],
        endpoint_url=os.environ["RAG_TEST_S3_ENDPOINT_URL"],
        access_key_id=os.environ.get("RAG_TEST_S3_ACCESS_KEY"),
        secret_access_key=os.environ.get("RAG_TEST_S3_SECRET_KEY"),
    )
    document_engine = create_engine(os.environ["DOCUMENT_TEST_DATABASE_URL"])
    ai_engine = create_engine(os.environ["RAG_TEST_DATABASE_URL"])
    documents = PostgresDocumentRepository(document_engine)
    indexing = PostgresIndexingRepository(ai_engine)
    qdrant = QdrantClient(url=os.environ["QDRANT_URL"])
    qdrant_index = QdrantCorpusIndex(qdrant)
    source = indexing.create_generation(
        f"rollout-source-{uuid.uuid4()}",
        {"encoder": "deterministic-test", "semantic_quality": False},
    )
    document_id = uuid.uuid4()
    generation_ids = [source["id"]]
    indexer = PersistentCorpusIndexer(
        S3CorpusStore(storage),
        indexing,
        tmp_path / "index-work",
        qdrant_index=qdrant_index,
    )
    pipeline = DocumentRagPipeline(
        documents=documents,
        artifacts=DocumentArtifactStore(storage),
        indexer=indexer,
        encoder=Encoder(),
        generation_id=source["id"],
        work_root=tmp_path / "ingestion-work",
        max_tokens=40,
    )
    try:
        published = pipeline.upload(
            "lesson.md", MARKDOWN.encode(), document_id=document_id
        )
        version_id = published["document_version_id"]
        rollout = GenerationRolloutService(
            documents,
            indexing,
            DocumentArtifactStore(storage),
            indexer,
            qdrant_index,
            Encoder(),
            tmp_path / "rollout-work",
        )
        prepared = rollout.prepare(
            source["id"],
            f"rollout-shadow-{uuid.uuid4()}",
            {"encoder": "deterministic-test", "semantic_quality": False},
            document_ids=[version_id],
        )
        target_id = prepared["generation_id"]
        generation_ids.append(target_id)
        assert prepared["phase"] == "CANARY"
        assert documents.active_version(document_id)["generation_id"] == source["id"]
        assert (
            rollout.parity(source["id"], target_id, document_ids=[version_id])["parity"]
            is True
        )
        assert rollout.expand(source["id"], target_id)["publication_unchanged"] is True
        assert rollout.switch(source["id"], target_id)["status"] == "ACTIVE"
        assert rollout.contract(source["id"], target_id)["objects_deleted"] is False
        assert (
            rollout.switch(target_id, source["id"], rollback=True)["rollback"] is True
        )
        assert (
            rollout.contract(target_id, source["id"])["source_retained_for_rollback"]
            is True
        )
        assert documents.active_version(document_id)["id"] == version_id
    finally:
        with document_engine.begin() as connection:
            connection.execute(
                delete(DocumentVersion).where(
                    DocumentVersion.document_id == document_id
                )
            )
            connection.execute(delete(DocumentRow).where(DocumentRow.id == document_id))
        with ai_engine.begin() as connection:
            connection.execute(
                delete(DocumentIndexingRun).where(
                    DocumentIndexingRun.generation_id.in_(generation_ids)
                )
            )
            connection.execute(
                delete(RetrievalGeneration).where(
                    RetrievalGeneration.id.in_(generation_ids)
                )
            )
        for prefix in (
            f"documents/{document_id}/",
            *(f"ai/corpora/{value}/" for value in generation_ids),
        ):
            for item in storage.list(prefix):
                storage.delete(item["Key"])
        for generation_id in generation_ids:
            name = collection_name(generation_id)
            if qdrant.collection_exists(name):
                qdrant.delete_collection(name)
        qdrant.close()
        document_engine.dispose()
        ai_engine.dispose()
