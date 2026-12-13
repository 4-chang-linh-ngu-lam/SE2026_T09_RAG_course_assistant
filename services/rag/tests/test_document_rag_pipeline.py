from __future__ import annotations

import os
import uuid

import pytest

from services.document.metadata import DocumentPublicationError
from services.document.object_store import DocumentArtifactStore
from services.document.tests.fake_repository import InMemoryDocumentRepository
from services.rag.indexing.artifact_store import S3CorpusStore
from services.rag.indexing.persistent import PersistentCorpusIndexer
from services.rag.indexing.rag_corpus import TextDocument
from services.rag.ingestion.idp import run_idp
from services.rag.ingestion.pipeline import DocumentRagPipeline
from services.rag.storage.s3 import S3Storage
from services.rag.tests.test_data_artifact_store import Encoder, FakeS3
from services.rag.tests.test_persistent_corpus import Repository

MARKDOWN = "# Bài học về nước\n\nNước sôi ở 100 °C ở điều kiện thường. " * 8


def make_pipeline(tmp_path, *, documents=None, idp_runner=run_idp):
    client = FakeS3()
    storage = S3Storage("rag-test", client=client)
    documents = documents or InMemoryDocumentRepository()
    indexer = PersistentCorpusIndexer(
        S3CorpusStore(storage),
        Repository(),
        tmp_path / "index-work",
    )
    generation_id = uuid.uuid4()
    pipeline = DocumentRagPipeline(
        documents=documents,
        artifacts=DocumentArtifactStore(storage),
        indexer=indexer,
        encoder=Encoder(),
        generation_id=generation_id,
        work_root=tmp_path / "ingestion-work",
        idp_runner=idp_runner,
        max_tokens=40,
    )
    return pipeline, documents, indexer, client, generation_id


def test_real_markdown_runs_from_raw_upload_to_publication(tmp_path):
    pipeline, documents, indexer, client, generation_id = make_pipeline(tmp_path)

    result = pipeline.upload("lesson.md", MARKDOWN.encode())

    assert result["status"] == "PUBLISHED"
    version_id = result["document_version_id"]
    document_id = result["document_id"]
    active = documents.active_version(document_id)
    assert active["id"] == version_id
    assert active["status"] == "INDEX_VERIFIED"
    assert active["generation_id"] == generation_id
    assert ("rag-test", active["raw_object_key"]) in client.objects
    assert ("rag-test", active["canonical_manifest_key"]) in client.objects

    _, canonical_text = pipeline.artifacts.download_canonical(
        active["canonical_manifest_key"],
        tmp_path / "canonical-download",
        expected_manifest_sha256=active["canonical_manifest_sha256"],
    )
    loaded = indexer.load_verified(
        TextDocument(str(version_id), canonical_text),
        generation_id=generation_id,
        canonical_sha256=active["canonical_sha256"],
        encoder=Encoder(),
        destination=tmp_path / "serving",
        max_tokens=40,
    )
    assert "Nước sôi ở 100 °C" in loaded["sources"][str(version_id)]
    assert loaded["manifest"]["generation_id"] == str(generation_id)


def test_quality_gate_failure_keeps_previous_version_active(tmp_path):
    documents = InMemoryDocumentRepository()
    pipeline, documents, indexer, _, _ = make_pipeline(tmp_path, documents=documents)
    first = pipeline.upload("lesson.md", MARKDOWN.encode())
    previous_active = first["document_version_id"]
    indexing_runs = len(indexer.repository.runs)

    def reject_after_real_idp(source, output_directory):
        report, _ = run_idp(source, output_directory)
        return report, False

    failing_pipeline = DocumentRagPipeline(
        documents=documents,
        artifacts=pipeline.artifacts,
        indexer=indexer,
        encoder=Encoder(),
        generation_id=pipeline.generation_id,
        work_root=tmp_path / "review-work",
        idp_runner=reject_after_real_idp,
        max_tokens=40,
    )
    rejected = failing_pipeline.upload(
        "lesson-replacement.md",
        (MARKDOWN + "\nNội dung cần xem lại.").encode(),
        document_id=first["document_id"],
    )

    assert rejected["status"] == "NEEDS_REVIEW"
    assert documents.active_version(first["document_id"])["id"] == previous_active
    assert len(indexer.repository.runs) == indexing_runs


def test_publication_cannot_move_to_older_sequence(tmp_path):
    pipeline, documents, _, _, _ = make_pipeline(tmp_path)
    first = pipeline.upload("lesson.md", MARKDOWN.encode())
    second = pipeline.upload(
        "lesson-2.md", MARKDOWN.encode(), document_id=first["document_id"]
    )
    older = documents.get_version(first["document_version_id"])
    documents.versions[older["id"]]["status"] = "INDEX_VERIFIED"

    with pytest.raises(DocumentPublicationError, match="older sequence"):
        documents.publish(older["id"])
    assert (
        documents.active_version(first["document_id"])["id"]
        == second["document_version_id"]
    )


def test_indexing_failure_does_not_publish_or_mark_idp_failed(tmp_path):
    pipeline, documents, _, _, _ = make_pipeline(tmp_path)
    first = pipeline.upload("lesson.md", MARKDOWN.encode())
    replacing = pipeline.upload(
        "replacement.md", MARKDOWN.encode(), document_id=first["document_id"]
    )
    assert replacing["status"] == "PUBLISHED"

    class FailingRepository(Repository):
        def complete_indexing(self, run_id, attempt_token, **kwargs):
            raise RuntimeError("simulated indexing metadata outage")

    failing_indexer = PersistentCorpusIndexer(
        S3CorpusStore(pipeline.artifacts.storage),
        FailingRepository(),
        tmp_path / "failed-index-work",
    )
    failing = DocumentRagPipeline(
        documents=documents,
        artifacts=pipeline.artifacts,
        indexer=failing_indexer,
        encoder=Encoder(),
        generation_id=uuid.uuid4(),
        work_root=tmp_path / "failed-ingestion-work",
        max_tokens=40,
    )
    with pytest.raises(RuntimeError, match="simulated indexing metadata outage"):
        failing.upload("third.md", MARKDOWN.encode(), document_id=first["document_id"])
    latest = max(documents.versions.values(), key=lambda value: value["sequence"])
    assert latest["status"] == "INDEXING"
    assert (
        documents.active_version(first["document_id"])["id"]
        == replacing["document_version_id"]
    )


@pytest.mark.integration
def test_real_document_postgresql_ai_postgresql_and_s3_pipeline(tmp_path):
    required = (
        "DOCUMENT_TEST_DATABASE_URL",
        "RAG_TEST_DATABASE_URL",
        "RAG_TEST_S3_ENDPOINT_URL",
    )
    if any(not os.environ.get(name) for name in required):
        pytest.skip("real Document, AI and S3 test settings are not configured")
    from sqlalchemy import create_engine, delete

    from services.document.metadata import Document as DocumentRow
    from services.document.metadata import DocumentVersion, PostgresDocumentRepository
    from services.rag.indexing.metadata import (
        DocumentIndexingRun,
        PostgresIndexingRepository,
        RetrievalGeneration,
    )

    storage = S3Storage(
        os.environ["RAG_TEST_S3_BUCKET"],
        endpoint_url=os.environ["RAG_TEST_S3_ENDPOINT_URL"],
        access_key_id=os.environ.get("RAG_TEST_S3_ACCESS_KEY"),
        secret_access_key=os.environ.get("RAG_TEST_S3_SECRET_KEY"),
        region_name=os.environ.get("RAG_TEST_S3_REGION", "us-east-1"),
    )
    storage.create_bucket()
    document_engine = create_engine(os.environ["DOCUMENT_TEST_DATABASE_URL"])
    ai_engine = create_engine(os.environ["RAG_TEST_DATABASE_URL"])
    documents = PostgresDocumentRepository(document_engine)
    ai_repository = PostgresIndexingRepository(ai_engine)
    generation = ai_repository.create_generation(
        f"document-stack-{uuid.uuid4()}",
        {"encoder": "deterministic-test", "dimension": 2},
    )
    generation_id = generation["id"]
    document_id = uuid.uuid4()
    qdrant = None
    if os.environ.get("QDRANT_URL"):
        from qdrant_client import QdrantClient

        from services.rag.indexing.qdrant_store import (
            QdrantCorpusIndex,
            collection_name,
        )

        qdrant = QdrantClient(url=os.environ["QDRANT_URL"])
    indexer = PersistentCorpusIndexer(
        S3CorpusStore(storage),
        ai_repository,
        tmp_path / "index-work",
        qdrant_index=QdrantCorpusIndex(qdrant) if qdrant else None,
    )
    pipeline = DocumentRagPipeline(
        documents=documents,
        artifacts=DocumentArtifactStore(storage),
        indexer=indexer,
        encoder=Encoder(),
        generation_id=generation_id,
        work_root=tmp_path / "ingestion-work",
        max_tokens=40,
    )
    try:
        result = pipeline.upload(
            "lesson.md", MARKDOWN.encode(), document_id=document_id
        )
        assert result["status"] == "PUBLISHED"
        active = documents.active_version(document_id)
        assert active["id"] == result["document_version_id"]
        _, text = pipeline.artifacts.download_canonical(
            active["canonical_manifest_key"], tmp_path / "canonical-download"
        )
        loaded = indexer.load_verified(
            TextDocument(str(active["id"]), text),
            generation_id=generation_id,
            canonical_sha256=active["canonical_sha256"],
            encoder=Encoder(),
            destination=tmp_path / "serving",
            max_tokens=40,
        )
        assert "Nước sôi ở 100 °C" in loaded["sources"][str(active["id"])]
        if qdrant:
            collection = collection_name(generation_id)
            assert qdrant.count(collection_name=collection, exact=True).count > 0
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
        for prefix in (f"documents/{document_id}/", f"ai/corpora/{generation_id}/"):
            objects = storage.client.list_objects_v2(
                Bucket=storage.bucket, Prefix=prefix
            ).get("Contents", [])
            for item in objects:
                storage.delete(item["Key"])
        if qdrant:
            qdrant.delete_collection(collection_name(generation_id))
            qdrant.close()


def test_publication_guard_keeps_previous_version_active(tmp_path):
    pipeline, documents, _, _, _ = make_pipeline(tmp_path)
    first = pipeline.upload("lesson.md", MARKDOWN.encode())

    def fenced():
        raise DocumentPublicationError("job attempt was fenced")

    pipeline.publication_guard = fenced
    with pytest.raises(DocumentPublicationError, match="fenced"):
        pipeline.upload(
            "replacement.md", MARKDOWN.encode(), document_id=first["document_id"]
        )
    latest = max(documents.versions.values(), key=lambda value: value["sequence"])
    assert latest["status"] == "CANONICAL_READY"
    assert (
        documents.active_version(first["document_id"])["id"]
        == first["document_version_id"]
    )
