from __future__ import annotations

import os
import uuid

import pytest

from services.document.metadata import DocumentPublicationError
from services.document.tests.fake_repository import InMemoryDocumentRepository
from services.rag.ingestion.deletion import DeletionService
from services.rag.ingestion.lineage import LineageService
from services.rag.ingestion.restore import MetadataRecoveryService
from services.rag.tests.test_document_rag_pipeline import MARKDOWN, make_pipeline


class QdrantDeleteRecorder:
    def __init__(self):
        self.deleted = []

    def delete_version(self, *, generation_id, document_version_id):
        self.deleted.append((generation_id, document_version_id))


def test_soft_delete_restore_preserves_lineage_and_artifacts(tmp_path):
    pipeline, documents, indexer, client, _ = make_pipeline(tmp_path)
    published = pipeline.upload("lesson.md", MARKDOWN.encode())
    service = DeletionService(
        documents,
        indexer.repository,
        pipeline.artifacts.storage,
    )

    lineage = LineageService(documents, indexer.repository).document(
        published["document_id"]
    )
    assert len(lineage["versions"]) == 1
    assert len(lineage["indexing_runs"]) == 1

    service.request(
        published["document_id"],
        requested_by=uuid.uuid4(),
        reason_code="TEACHER_REQUEST",
    )
    assert documents.active_version(published["document_id"]) is None
    deleted = service.run_next(published["document_id"])

    assert deleted["status"] == "deleted"
    version = documents.get_version(published["document_version_id"])
    assert ("rag-test", version["raw_object_key"]) in client.objects
    assert ("rag-test", version["canonical_manifest_key"]) in client.objects
    restored = service.restore(published["document_id"])
    assert restored["active_version_id"] == published["document_version_id"]
    assert (
        documents.active_version(published["document_id"])["id"]
        == published["document_version_id"]
    )


def test_hard_delete_cleans_all_derived_artifacts_and_is_idempotent(tmp_path):
    documents = InMemoryDocumentRepository(allow_hard_delete=True)
    pipeline, documents, indexer, client, generation_id = make_pipeline(
        tmp_path, documents=documents
    )
    published = pipeline.upload("lesson.md", MARKDOWN.encode())
    qdrant = QdrantDeleteRecorder()
    service = DeletionService(
        documents,
        indexer.repository,
        pipeline.artifacts.storage,
        qdrant_index=qdrant,
    )

    service.request(
        published["document_id"],
        requested_by=uuid.uuid4(),
        reason_code="PRIVACY_REQUEST",
        mode="HARD_DELETE",
    )
    deleted = service.run_next(published["document_id"])

    assert deleted["status"] == "deleted"
    assert qdrant.deleted == [(generation_id, str(published["document_version_id"]))]
    assert documents.active_version(published["document_id"]) is None
    version = documents.get_version(published["document_version_id"])
    assert version["status"] == "DELETED"
    assert ("rag-test", version["raw_object_key"]) not in client.objects
    assert ("rag-test", version["canonical_manifest_key"]) not in client.objects
    assert all(run["status"] == "DELETED" for run in indexer.repository.runs.values())
    assert service.run_next(published["document_id"])["status"] == "already_done"


def test_hard_delete_is_disabled_by_default(tmp_path):
    pipeline, documents, indexer, _, _ = make_pipeline(tmp_path)
    published = pipeline.upload("lesson.md", MARKDOWN.encode())
    service = DeletionService(documents, indexer.repository, pipeline.artifacts.storage)

    with pytest.raises(DocumentPublicationError, match="explicitly enabled"):
        service.request(
            published["document_id"],
            requested_by=uuid.uuid4(),
            reason_code="PRIVACY_REQUEST",
            mode="HARD_DELETE",
        )


@pytest.mark.integration
def test_metadata_backup_restore_and_fail_closed_recovery(tmp_path):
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
    from services.document.object_store import DocumentArtifactStore
    from services.rag.indexing.artifact_store import S3CorpusStore
    from services.rag.indexing.metadata import (
        DocumentIndexingRun,
        PostgresIndexingRepository,
        RetrievalGeneration,
    )
    from services.rag.indexing.persistent import PersistentCorpusIndexer
    from services.rag.ingestion.pipeline import DocumentRagPipeline
    from services.rag.storage.s3 import S3Storage
    from services.rag.tests.test_data_artifact_store import Encoder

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
        f"recovery-{uuid.uuid4()}", {"encoder": "deterministic-test", "dimension": 2}
    )
    generation_id = generation["id"]
    document_id = uuid.uuid4()
    indexer = PersistentCorpusIndexer(
        S3CorpusStore(storage), ai_repository, tmp_path / "index-work"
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
    recovery = MetadataRecoveryService(documents, ai_repository, storage)
    try:
        result = pipeline.upload(
            "lesson.md", MARKDOWN.encode(), document_id=document_id
        )
        assert result["status"] == "PUBLISHED"
        backup = recovery.export(document_id)
        assert backup["contains_source_content"] is False
        assert backup["contains_secrets"] is False
        assert backup["document"]["active_version_id"] == str(
            result["document_version_id"]
        )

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
        restored = recovery.restore(backup)
        assert restored["missing_artifacts"] == []
        assert (
            documents.active_version(document_id)["id"] == result["document_version_id"]
        )

        active = documents.active_version(document_id)
        storage.delete(active["canonical_manifest_key"])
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
        recovered = recovery.restore(backup)
        assert recovered["active_version_cleared"] is True
        assert documents.active_version(document_id) is None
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


@pytest.mark.integration
def test_real_qdrant_rebuild_and_hard_delete(tmp_path):
    required = (
        "DOCUMENT_TEST_DATABASE_URL",
        "RAG_TEST_DATABASE_URL",
        "RAG_TEST_S3_ENDPOINT_URL",
        "QDRANT_URL",
    )
    if any(not os.environ.get(name) for name in required):
        pytest.skip("real Document, AI, S3 and Qdrant settings are not configured")
    from qdrant_client import QdrantClient
    from sqlalchemy import create_engine, delete

    from services.document.metadata import (
        DeletionJob,
        DocumentVersion,
        PostgresDocumentRepository,
    )
    from services.document.metadata import Document as DocumentRow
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

    storage = S3Storage(
        os.environ["RAG_TEST_S3_BUCKET"],
        endpoint_url=os.environ["RAG_TEST_S3_ENDPOINT_URL"],
        access_key_id=os.environ.get("RAG_TEST_S3_ACCESS_KEY"),
        secret_access_key=os.environ.get("RAG_TEST_S3_SECRET_KEY"),
        region_name=os.environ.get("RAG_TEST_S3_REGION", "us-east-1"),
    )
    storage.create_bucket()
    qdrant = QdrantClient(url=os.environ["QDRANT_URL"])
    qdrant_index = QdrantCorpusIndex(qdrant)
    document_engine = create_engine(os.environ["DOCUMENT_TEST_DATABASE_URL"])
    ai_engine = create_engine(os.environ["RAG_TEST_DATABASE_URL"])
    documents = PostgresDocumentRepository(document_engine, allow_hard_delete=True)
    ai_repository = PostgresIndexingRepository(ai_engine)
    generation = ai_repository.create_generation(
        f"hard-delete-{uuid.uuid4()}", {"encoder": "deterministic-test", "dimension": 2}
    )
    generation_id = generation["id"]
    document_id = uuid.uuid4()
    indexer = PersistentCorpusIndexer(
        S3CorpusStore(storage),
        ai_repository,
        tmp_path / "index-work",
        qdrant_index=qdrant_index,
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
    service = DeletionService(
        documents,
        ai_repository,
        storage,
        qdrant_index=qdrant_index,
    )
    try:
        result = pipeline.upload(
            "lesson.md", MARKDOWN.encode(), document_id=document_id
        )
        assert result["status"] == "PUBLISHED"
        assert (
            qdrant.count(
                collection_name=collection_name(generation_id), exact=True
            ).count
            > 0
        )
        from services.rag.ingestion.restore import QdrantRecoveryService

        qdrant.delete_collection(collection_name(generation_id))
        rebuilt = QdrantRecoveryService(
            documents,
            ai_repository,
            storage,
            qdrant_index,
            Encoder(),
            tmp_path / "qdrant-recovery",
        ).rebuild_from_canonical(generation_id=generation_id)
        assert rebuilt["runs"] == 1
        assert rebuilt["points"] > 0
        assert rebuilt["active_versions"] == 1
        assert rebuilt["retrieval_verified_runs"] == 1
        assert rebuilt["semantic_quality"] is False
        service.request(
            document_id,
            requested_by=uuid.uuid4(),
            reason_code="PRIVACY_REQUEST",
            mode="HARD_DELETE",
        )
        assert service.run_next(document_id)["status"] == "deleted"
        assert (
            qdrant.count(
                collection_name=collection_name(generation_id), exact=True
            ).count
            == 0
        )
        assert documents.active_version(document_id) is None
        assert (
            documents.get_version(result["document_version_id"])["status"] == "DELETED"
        )
        assert service.run_next(document_id)["status"] == "already_done"
        for prefix in (f"documents/{document_id}/", f"ai/corpora/{generation_id}/"):
            assert storage.list(prefix) == []
    finally:
        with document_engine.begin() as connection:
            connection.execute(
                delete(DeletionJob).where(DeletionJob.document_id == document_id)
            )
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
            for item in storage.list(prefix):
                storage.delete(item["Key"])
        qdrant.delete_collection(collection_name(generation_id))
        qdrant.close()
