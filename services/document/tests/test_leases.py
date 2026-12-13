from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, delete, update

from services.document.metadata import (
    Document,
    DocumentVersion,
    PostgresDocumentRepository,
)


@pytest.mark.integration
def test_document_expired_lease_can_be_reclaimed():
    url = os.environ.get("DOCUMENT_TEST_DATABASE_URL")
    if not url:
        pytest.skip("DOCUMENT_TEST_DATABASE_URL is not configured")
    engine = create_engine(url)
    repository = PostgresDocumentRepository(engine)
    document_id = uuid.uuid4()
    version_id = uuid.uuid4()
    try:
        repository.ensure_document(document_id)
        repository.create_version(
            document_id,
            version_id,
            original_filename="lease.md",
            media_type="text/markdown",
            byte_size=10,
            source_sha256="a" * 64,
            raw_object_key=f"test/{uuid.uuid4()}/source.md",
        )
        attempt = uuid.uuid4()
        repository.begin_idp(version_id, attempt, worker_id="worker-a", lease_seconds=3)
        repository.heartbeat_idp(
            version_id, attempt, worker_id="worker-a", lease_seconds=3
        )
        with engine.begin() as connection:
            connection.execute(
                update(DocumentVersion)
                .where(DocumentVersion.id == version_id)
                .values(lease_expires_at="2000-01-01T00:00:00Z")
            )
        assert repository.requeue_expired_idp() == [version_id]
        reclaimed = repository.begin_idp(
            version_id, uuid.uuid4(), worker_id="worker-b", lease_seconds=3
        )
        assert reclaimed["processing_attempt_token"] != attempt
    finally:
        with engine.begin() as connection:
            connection.execute(
                delete(DocumentVersion).where(DocumentVersion.id == version_id)
            )
            connection.execute(delete(Document).where(Document.id == document_id))
        engine.dispose()
