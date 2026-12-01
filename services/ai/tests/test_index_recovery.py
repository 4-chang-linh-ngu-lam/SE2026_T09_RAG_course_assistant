import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.config import Settings
from app.integrations.document_client import ActiveGrant, GrantSnapshot, IndexRebuildResult
from app.modules.indexing.corpora import active_corpora
from app.modules.indexing.models import IndexedDocumentVersion, IndexStatus
from app.modules.indexing.recovery import (
    enqueue_index_recovery,
    process_next_index_recovery_job,
    recover_stale_index_recovery_jobs,
)
from app.modules.indexing.recovery_models import IndexRecoveryJob, IndexRecoveryStatus
from app.runtime.rag_runtime import RagRuntime


def configured_runtime(root: Path) -> RagRuntime:
    return RagRuntime(
        Settings(
            ai_index_root=root,
            document_mode="http",
            document_api_url="http://document.test",
            ai_embedding_model_path=root / "encoder.onnx",
            ai_embedding_tokenizer_path=root / "tokenizer",
            ai_embedding_repo="test/repo",
            ai_embedding_revision="test-revision",
            ai_embedding_variant="query-passage",
        )
    )


def add_recovery(database, *, document_id, version_id, expected_index_ref):
    with database.SessionLocal.begin() as session:
        job = IndexRecoveryJob(
            recovery_key=uuid4(),
            document_id=document_id,
            document_version_id=version_id,
            expected_index_ref=expected_index_ref,
            target_compatibility_id="test-target",
            status=IndexRecoveryStatus.ACCEPTED,
            next_action_at=datetime.now(UTC),
        )
        session.add(job)
        session.flush()
        return job.id, job.recovery_key


def test_missing_or_incompatible_corpus_creates_one_durable_recovery(sqlite_db, tmp_path):
    runtime = configured_runtime(tmp_path)
    document_id, version_id = uuid4(), uuid4()
    generation_id = uuid4()
    grant = ActiveGrant(
        document_id=document_id,
        document_version_id=version_id,
        source_id=str(version_id),
        index_ref=str(generation_id),
    )
    snapshot = GrantSnapshot(class_id=uuid4(), school_id=uuid4(), grants=(grant,))

    assert list(active_corpora(sqlite_db, runtime, snapshot)) == []
    first = enqueue_index_recovery(
        sqlite_db,
        runtime,
        document_id=document_id,
        version_id=version_id,
        expected_index_ref=grant.index_ref,
        target_compatibility_id="profile-v1",
    )
    again = enqueue_index_recovery(
        sqlite_db,
        runtime,
        document_id=document_id,
        version_id=version_id,
        expected_index_ref=grant.index_ref,
        target_compatibility_id="profile-v1",
    )
    assert first == again
    with sqlite_db.SessionLocal() as session:
        rows = session.scalars(select(IndexRecoveryJob)).all()
    assert len(rows) == 1
    assert rows[0].status == IndexRecoveryStatus.ACCEPTED
    assert rows[0].expected_index_ref == grant.index_ref

    with sqlite_db.SessionLocal.begin() as session:
        completed = session.get(IndexRecoveryJob, first)
        completed.status = IndexRecoveryStatus.SUCCEEDED
        completed.result_index_ref = grant.index_ref
    next_recovery = enqueue_index_recovery(
        sqlite_db,
        runtime,
        document_id=document_id,
        version_id=version_id,
        expected_index_ref=grant.index_ref,
        target_compatibility_id="profile-v1",
    )
    assert next_recovery is not None
    assert next_recovery != first
    with sqlite_db.SessionLocal() as session:
        assert len(session.scalars(select(IndexRecoveryJob)).all()) == 2


def test_incompatible_corpus_is_never_served_and_schedules_rebuild(sqlite_db, tmp_path):
    runtime = configured_runtime(tmp_path)
    runtime.try_encoder = lambda: SimpleNamespace(identity={"profile_id": "profile-v1"})
    document_id, version_id, generation_id = uuid4(), uuid4(), uuid4()
    grant = ActiveGrant(
        document_id=document_id,
        document_version_id=version_id,
        source_id=str(version_id),
        index_ref=str(generation_id),
    )
    snapshot = GrantSnapshot(class_id=uuid4(), school_id=uuid4(), grants=(grant,))
    with sqlite_db.SessionLocal.begin() as session:
        session.add(
            IndexedDocumentVersion(
                document_version_id=version_id,
                document_id=document_id,
                status=IndexStatus.READY,
                corpus_generation_id=generation_id,
                artifact_path=str(tmp_path / str(generation_id)),
                source_sha256="a" * 64,
            )
        )

    assert list(active_corpora(sqlite_db, runtime, snapshot)) == []
    with sqlite_db.SessionLocal() as session:
        index = session.get(IndexedDocumentVersion, version_id)
        recovery = session.scalar(select(IndexRecoveryJob))
    assert index.status == IndexStatus.FAILED
    assert index.corpus_generation_id is None
    assert recovery is not None
    assert recovery.expected_index_ref == str(generation_id)


def test_recovery_worker_keeps_stable_identity_retries_and_observes_document_terminal_state(
    sqlite_db, tmp_path
):
    runtime = configured_runtime(tmp_path)
    document_id, version_id, document_job_id = uuid4(), uuid4(), uuid4()
    local_job_id, recovery_key = add_recovery(
        sqlite_db,
        document_id=document_id,
        version_id=version_id,
        expected_index_ref="old-index-ref",
    )

    class Document:
        requests = 0
        polls = 0

        async def request_index_rebuild(self, doc_id, ver_id, key, expected, _correlation):
            self.requests += 1
            assert (doc_id, ver_id, key, expected) == (
                document_id,
                version_id,
                recovery_key,
                "old-index-ref",
            )
            return IndexRebuildResult(
                recovery_key=key,
                job_id=document_job_id,
                document_id=doc_id,
                version_id=ver_id,
                status="PROCESSING",
                index_ref=None,
                error_code=None,
                active_version=True,
                authorized=True,
            )

        async def get_index_rebuild(self, doc_id, ver_id, job_id, key, _expected, _correlation):
            self.polls += 1
            assert (doc_id, ver_id, job_id, key) == (
                document_id,
                version_id,
                document_job_id,
                recovery_key,
            )
            return IndexRebuildResult(
                recovery_key=key,
                job_id=job_id,
                document_id=document_id,
                version_id=ver_id,
                status="FAILED",
                index_ref=None,
                error_code="INGESTION_REJECTED",
                active_version=True,
                authorized=True,
            )

    document = Document()
    first = asyncio.run(
        process_next_index_recovery_job(sqlite_db, runtime, document, "corr-1")
    )
    assert first["index_recovery_retried"] == 1
    with sqlite_db.SessionLocal() as session:
        waiting = session.get(IndexRecoveryJob, local_job_id)
    assert waiting.status == IndexRecoveryStatus.WAITING_DOCUMENT
    assert waiting.recovery_key == recovery_key
    assert waiting.document_job_id == document_job_id

    with sqlite_db.SessionLocal.begin() as session:
        session.get(IndexRecoveryJob, local_job_id).next_action_at = datetime.now(UTC) - timedelta(seconds=1)
    terminal = asyncio.run(
        process_next_index_recovery_job(sqlite_db, runtime, document, "corr-2")
    )
    assert terminal["index_recovery_failed"] == 1
    assert document.requests == 1
    assert document.polls == 1
    with sqlite_db.SessionLocal() as session:
        failed = session.get(IndexRecoveryJob, local_job_id)
    assert failed.status == IndexRecoveryStatus.FAILED
    assert failed.error_code == "INGESTION_REJECTED"


def test_recovery_restart_restores_durable_job_without_changing_identity(sqlite_db):
    document_id, version_id = uuid4(), uuid4()
    job_id, recovery_key = add_recovery(
        sqlite_db,
        document_id=document_id,
        version_id=version_id,
        expected_index_ref="old-index-ref",
    )
    with sqlite_db.SessionLocal.begin() as session:
        job = session.get(IndexRecoveryJob, job_id)
        job.status = IndexRecoveryStatus.PROCESSING
        job.run_id = uuid4()
        job.lease_until = datetime.now(UTC) - timedelta(minutes=10)

    assert recover_stale_index_recovery_jobs(sqlite_db, 300) == 1
    with sqlite_db.SessionLocal() as session:
        recovered = session.get(IndexRecoveryJob, job_id)
    assert recovered.status == IndexRecoveryStatus.ACCEPTED
    assert recovered.recovery_key == recovery_key
    assert recovered.run_id is None
    assert recovered.lease_until is None


def test_recovery_succeeds_only_after_document_and_local_corpus_match(
    sqlite_db, tmp_path, monkeypatch
):
    from app.modules.indexing import recovery

    runtime = configured_runtime(tmp_path)
    document_id, version_id, generation_id = uuid4(), uuid4(), uuid4()
    artifact_dir = tmp_path / str(generation_id)
    artifact_dir.mkdir()
    with sqlite_db.SessionLocal.begin() as session:
        session.add(
            IndexedDocumentVersion(
                document_version_id=version_id,
                document_id=document_id,
                status=IndexStatus.READY,
                corpus_generation_id=generation_id,
                artifact_path=str(artifact_dir.resolve()),
                source_sha256="b" * 64,
            )
        )
    local_job_id, recovery_key = add_recovery(
        sqlite_db,
        document_id=document_id,
        version_id=version_id,
        expected_index_ref="old-index-ref",
    )
    monkeypatch.setattr(RagRuntime, "try_encoder", lambda _runtime: object())
    monkeypatch.setattr(recovery, "corpus_is_compatible", lambda _path, encoder: True)

    class Document:
        async def request_index_rebuild(self, doc_id, ver_id, key, _expected, _correlation):
            return IndexRebuildResult(
                recovery_key=key,
                job_id=uuid4(),
                document_id=doc_id,
                version_id=ver_id,
                status="SUCCEEDED",
                index_ref=str(generation_id),
                error_code=None,
                active_version=True,
                authorized=True,
            )

    result = asyncio.run(
        process_next_index_recovery_job(sqlite_db, runtime, Document(), "corr-recovery")
    )
    assert result["index_recovery_completed"] == 1
    with sqlite_db.SessionLocal() as session:
        completed = session.get(IndexRecoveryJob, local_job_id)
    assert completed.status == IndexRecoveryStatus.SUCCEEDED
    assert completed.recovery_key == recovery_key
    assert completed.result_index_ref == str(generation_id)


def test_recovery_does_not_report_remote_success_when_local_generation_is_missing(
    sqlite_db, tmp_path, monkeypatch
):
    runtime = configured_runtime(tmp_path)
    document_id, version_id, generation_id = uuid4(), uuid4(), uuid4()
    local_job_id, recovery_key = add_recovery(
        sqlite_db,
        document_id=document_id,
        version_id=version_id,
        expected_index_ref="old-index-ref",
    )

    class Document:
        async def request_index_rebuild(self, doc_id, ver_id, key, _expected, _correlation):
            return IndexRebuildResult(
                recovery_key=key,
                job_id=uuid4(),
                document_id=doc_id,
                version_id=ver_id,
                status="SUCCEEDED",
                index_ref=str(generation_id),
                error_code=None,
                active_version=True,
                authorized=True,
            )

    result = asyncio.run(
        process_next_index_recovery_job(sqlite_db, runtime, Document(), "corr-recovery")
    )
    assert result["index_recovery_failed"] == 1
    with sqlite_db.SessionLocal() as session:
        failed = session.get(IndexRecoveryJob, local_job_id)
    assert failed.status == IndexRecoveryStatus.FAILED
    assert failed.recovery_key == recovery_key
    assert failed.error_code == "REBUILT_INDEX_NOT_USABLE"


@pytest.mark.parametrize(
    ("active_version", "authorized"),
    [(False, True), (True, False)],
)
def test_recovery_does_not_restore_superseded_or_revoked_source_access(
    sqlite_db, tmp_path, active_version, authorized
):
    runtime = configured_runtime(tmp_path)
    document_id, version_id = uuid4(), uuid4()
    local_job_id, recovery_key = add_recovery(
        sqlite_db,
        document_id=document_id,
        version_id=version_id,
        expected_index_ref="old-index-ref",
    )

    class Document:
        async def request_index_rebuild(self, doc_id, ver_id, key, _expected, _correlation):
            return IndexRebuildResult(
                recovery_key=key,
                job_id=uuid4(),
                document_id=doc_id,
                version_id=ver_id,
                status="SUCCEEDED",
                index_ref="some-index",
                error_code=None,
                active_version=active_version,
                authorized=authorized,
            )

    result = asyncio.run(
        process_next_index_recovery_job(sqlite_db, runtime, Document(), "corr-access")
    )
    assert result["index_recovery_failed"] == 1
    with sqlite_db.SessionLocal() as session:
        blocked = session.get(IndexRecoveryJob, local_job_id)
    assert blocked.status == IndexRecoveryStatus.FAILED
    assert blocked.recovery_key == recovery_key
    assert blocked.result_index_ref is None
    assert blocked.error_code == "DOCUMENT_SOURCE_REVOKED_OR_SUPERSEDED"
