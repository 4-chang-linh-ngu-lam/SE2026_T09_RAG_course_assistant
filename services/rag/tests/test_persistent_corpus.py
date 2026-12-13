from __future__ import annotations

import hashlib
import os
import uuid

import pytest

from services.rag.contracts.indexing import IndexingKey
from services.rag.indexing.artifact_store import S3CorpusStore
from services.rag.indexing.persistent import PersistentCorpusIndexer
from services.rag.indexing.rag_corpus import TextDocument
from services.rag.retrieval.corpus import load_retriever
from services.rag.storage.s3 import S3Storage
from services.rag.tests.test_data_artifact_store import Encoder, FakeS3


class Repository:
    def __init__(self):
        self.runs = {}

    def start_indexing(self, generation_id, key, *, attempt_token, **kwargs):
        identity = (
            generation_id,
            key.document_version_id,
            key.canonical_sha256,
            key.identity_hash,
        )
        run = self.runs.get(identity)
        if run and run["status"] == "VERIFIED":
            return {"run": run, "claimed": False}
        run = {
            "id": uuid.uuid4(),
            "generation_id": generation_id,
            "document_version_id": key.document_version_id,
            "canonical_sha256": key.canonical_sha256,
            "indexing_identity_hash": key.identity_hash,
            "status": "RUNNING",
            "attempt_token": attempt_token,
        }
        self.runs[identity] = run
        return {"run": run, "claimed": True}

    def heartbeat_indexing(self, run_id, attempt_token, **kwargs):
        return None

    def complete_indexing(self, run_id, attempt_token, *, artifact_manifest_key, artifact_manifest_sha256):
        for run in self.runs.values():
            if run["id"] == run_id and run["attempt_token"] == attempt_token and run["status"] == "RUNNING":
                run.update(
                    status="VERIFIED",
                    artifact_manifest_key=artifact_manifest_key,
                    artifact_manifest_sha256=artifact_manifest_sha256,
                )
                return run
        raise AssertionError("invalid fencing token")

    def fail_indexing(self, run_id, attempt_token, *, error_code):
        for run in self.runs.values():
            if run["id"] == run_id and run["attempt_token"] == attempt_token:
                run["status"] = "FAILED"
                run["error_code"] = error_code
                return
        raise AssertionError("invalid fencing token")

    def artifact_references(self):
        return [run for run in self.runs.values() if run.get("artifact_manifest_key")]

    def mark_deleted(self, document_version_ids):
        count = 0
        for run in self.runs.values():
            if run["document_version_id"] in document_version_ids:
                run["status"] = "DELETED"
                count += 1
        return count

    def lineage_for_versions(self, document_version_ids):
        return [run for run in self.runs.values() if run["document_version_id"] in document_version_ids]

    def verified_run(self, generation_id, key):
        for run in self.runs.values():
            if (
                run["generation_id"] == generation_id
                and run["document_version_id"] == key.document_version_id
                and run["canonical_sha256"] == key.canonical_sha256
                and run["indexing_identity_hash"] == key.identity_hash
                and run["status"] == "VERIFIED"
            ):
                return run
        return None


def test_existing_corpus_pipeline_round_trips_through_persistent_adapters(tmp_path):
    repository = Repository()
    store = S3CorpusStore(S3Storage("rag-test", client=FakeS3()))
    indexer = PersistentCorpusIndexer(store, repository, tmp_path / "work")
    generation_id = uuid.uuid4()
    document = TextDocument("doc-version-1", "# Bài 1\n\nNước sôi ở 100 °C. " * 20)
    canonical_sha256 = hashlib.sha256(document.text.encode()).hexdigest()

    indexed = indexer.index(
        document,
        generation_id=generation_id,
        canonical_sha256=canonical_sha256,
        encoder=Encoder(),
        max_tokens=40,
    )

    assert indexed["status"] == "verified"
    repeated = indexer.index(
        document,
        generation_id=generation_id,
        canonical_sha256=canonical_sha256,
        encoder=Encoder(),
        max_tokens=40,
    )
    assert repeated["status"] == "already_verified"

    loaded = indexer.load_verified(
        document,
        generation_id=generation_id,
        canonical_sha256=canonical_sha256,
        encoder=Encoder(),
        destination=tmp_path / "serving",
        max_tokens=40,
    )
    retriever, _, _ = load_retriever(loaded["directory"], encoder=Encoder())
    assert len(retriever.children) == loaded["manifest"]["children"]
    assert loaded["manifest"]["generation_id"] == str(generation_id)
    assert loaded["manifest"]["canonical_sha256"] == canonical_sha256


@pytest.mark.integration
def test_real_postgresql_and_s3_pipeline(tmp_path):
    if not os.environ.get("RAG_TEST_DATABASE_URL") or not os.environ.get("RAG_TEST_S3_ENDPOINT_URL"):
        pytest.skip("real PostgreSQL and S3 test settings are not configured")
    from sqlalchemy import create_engine, delete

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
    engine = create_engine(os.environ["RAG_TEST_DATABASE_URL"])
    repository = PostgresIndexingRepository(engine)
    generation = repository.create_generation(
        f"stack-{uuid.uuid4()}", {"encoder": "deterministic-test", "dimension": 2}
    )
    generation_id = generation["id"]
    document = TextDocument(uuid.uuid4().hex, "# Kiểm tra\n\nNội dung cần lưu. " * 20)
    canonical_sha256 = hashlib.sha256(document.text.encode()).hexdigest()
    indexer = PersistentCorpusIndexer(S3CorpusStore(storage), repository, tmp_path / "work")
    try:
        result = indexer.index(
            document,
            generation_id=generation_id,
            canonical_sha256=canonical_sha256,
            encoder=Encoder(),
            max_tokens=40,
        )
        assert result["status"] == "verified"
        loaded = indexer.load_verified(
            document,
            generation_id=generation_id,
            canonical_sha256=canonical_sha256,
            encoder=Encoder(),
            destination=tmp_path / "serving",
            max_tokens=40,
        )
        assert loaded["sources"][document.source_id] == document.text
        repository.activate_generation(
            generation_id,
            [IndexingKey(document.source_id, canonical_sha256, loaded["manifest"]["indexing_identity"])],
        )
    finally:
        with engine.begin() as connection:
            connection.execute(delete(DocumentIndexingRun).where(
                DocumentIndexingRun.generation_id == generation_id
            ))
            connection.execute(delete(RetrievalGeneration).where(
                RetrievalGeneration.id == generation_id
            ))
        engine.dispose()
        objects = storage.client.list_objects_v2(
            Bucket=storage.bucket, Prefix=f"ai/corpora/{generation_id}/"
        ).get("Contents", [])
        for item in objects:
            storage.delete(item["Key"])
