from __future__ import annotations

import os
import uuid

import pytest

pytest.importorskip("sqlalchemy")
from sqlalchemy import create_engine, delete, update
from sqlalchemy.dialects.postgresql import JSONB

from services.rag.contracts.indexing import IndexingKey
from services.rag.indexing.metadata import (
    Base,
    DocumentIndexingRun,
    IndexingAttemptConflict,
    PostgresIndexingRepository,
    RetrievalGeneration,
)


def test_indexing_key_binds_identity_and_normalizes_hashes():
    identity = {"encoder": "e5", "dimension": 384}
    key = IndexingKey("version-1", "A" * 64, identity)
    assert key.canonical_sha256 == "a" * 64
    assert key.identity_hash == IndexingKey("version-2", "b" * 64, identity).identity_hash
    assert key.identity_hash != IndexingKey("version-1", "a" * 64, {"encoder": "other"}).identity_hash


def test_metadata_uses_a_rag_owned_schema_and_postgresql_types():
    assert Base.metadata.schema is None
    assert RetrievalGeneration.__table__.schema == "rag_data"
    assert DocumentIndexingRun.__table__.schema == "rag_data"
    generation_fk = next(iter(DocumentIndexingRun.__table__.c.generation_id.foreign_keys))
    assert generation_fk.column.table.schema == "rag_data"
    assert isinstance(DocumentIndexingRun.__table__.c.indexing_identity.type, JSONB)


@pytest.mark.integration
def test_postgresql_indexing_repository_concurrency_and_activation():
    url = os.environ.get("RAG_TEST_DATABASE_URL")
    if not url:
        pytest.skip("RAG_TEST_DATABASE_URL is not configured")
    engine = create_engine(url)
    repository = PostgresIndexingRepository(engine)
    generation = repository.create_generation(
        f"test-{uuid.uuid4()}", {"encoder": "test", "dimension": 2}
    )
    key = IndexingKey(uuid.uuid4().hex, "a" * 64, {"encoder": "test"})
    generation_id = generation["id"]
    first_attempt = uuid.uuid4()
    try:
        claim = repository.start_indexing(generation_id, key, attempt_token=first_attempt)
        assert claim["claimed"] is True
        with pytest.raises(IndexingAttemptConflict):
            repository.start_indexing(generation_id, key, attempt_token=uuid.uuid4())
        run = repository.complete_indexing(
            claim["run"]["id"],
            first_attempt,
            artifact_manifest_key=f"test/{uuid.uuid4()}/manifest.json",
            artifact_manifest_sha256="b" * 64,
        )
        assert run["status"] == "VERIFIED"
        assert repository.start_indexing(
            generation_id, key, attempt_token=uuid.uuid4()
        )["claimed"] is False
        assert repository.activate_generation(generation_id, [key])["status"] == "ACTIVE"
        assert repository.active_generation()["id"] == generation_id
        assert repository.status_counts(generation_id) == {"VERIFIED": 1}
    finally:
        with engine.begin() as connection:
            connection.execute(
                delete(DocumentIndexingRun).where(DocumentIndexingRun.generation_id == generation_id)
            )
            connection.execute(
                delete(RetrievalGeneration).where(RetrievalGeneration.id == generation_id)
            )
        engine.dispose()


@pytest.mark.integration
def test_postgresql_expired_lease_can_be_reclaimed():
    url = os.environ.get("RAG_TEST_DATABASE_URL")
    if not url:
        pytest.skip("RAG_TEST_DATABASE_URL is not configured")
    engine = create_engine(url)
    repository = PostgresIndexingRepository(engine)
    generation = repository.create_generation(
        f"lease-{uuid.uuid4()}", {"encoder": "lease-test", "dimension": 2}
    )
    key = IndexingKey(uuid.uuid4().hex, "c" * 64, {"encoder": "lease-test"})
    generation_id = generation["id"]
    try:
        claim = repository.start_indexing(
            generation_id, key, attempt_token=uuid.uuid4(), worker_id="worker-a", lease_seconds=3
        )
        run_id = claim["run"]["id"]
        repository.heartbeat_indexing(
            run_id,
            claim["run"]["attempt_token"],
            worker_id="worker-a",
            lease_seconds=3,
        )
        with engine.begin() as connection:
            connection.execute(
                update(DocumentIndexingRun)
                .where(DocumentIndexingRun.id == run_id)
                .values(lease_expires_at="2000-01-01T00:00:00Z")
            )
        assert repository.requeue_expired_indexing(generation_id) == [run_id]
        reclaimed = repository.start_indexing(
            generation_id, key, attempt_token=uuid.uuid4(), worker_id="worker-b", lease_seconds=3
        )
        assert reclaimed["claimed"] is True
        assert reclaimed["run"]["attempt_token"] != claim["run"]["attempt_token"]
    finally:
        with engine.begin() as connection:
            connection.execute(delete(DocumentIndexingRun).where(
                DocumentIndexingRun.generation_id == generation_id
            ))
            connection.execute(delete(RetrievalGeneration).where(
                RetrievalGeneration.id == generation_id
            ))
        engine.dispose()
