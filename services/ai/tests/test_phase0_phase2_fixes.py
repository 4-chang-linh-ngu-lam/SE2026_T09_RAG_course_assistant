from __future__ import annotations

import asyncio
import fnmatch
import json
import logging
import time
from pathlib import Path
from threading import Event, Lock, Thread
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import AsyncMock
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from rag.generation.pipeline import GroundedTaskPipeline
from rag.generation.runtime.scheduler import (
    P0_INTERACTIVE,
    P2_BACKGROUND,
    SchedulerBusy,
    SlotCancelled,
)
from rag.indexing.canonical_text import PROJECTION_VERSION
from rag.indexing.rag_corpus import TextDocument, build_corpus
from sqlalchemy import select

import app.background_worker as worker
from app.common.errors import AppError
from app.common.logging import RedactionFilter
from app.config import Settings
from app.integrations.core_client import CoreClient, CurrentUser
from app.integrations.document_client import ActiveGrant, GrantSnapshot, HttpDocumentClient
from app.integrations.learning_client import HttpLearningClient
from app.main import create_app
from app.modules.indexing import corpora
from app.modules.indexing.builder import retry_next_index
from app.modules.indexing.models import IndexedDocumentVersion, IndexStatus
from app.modules.indexing.service import (
    claim_rebuild,
    invalidate_grants,
    record_build_attempt_failure,
    renew_build_lease,
    request_build,
)
from app.modules.quiz import service as quiz_service
from app.modules.quiz.models import DraftStatus, JobStatus, QuizItemDraft, QuizJob
from app.modules.tutor import canonical_fallback
from app.modules.tutor.canonical_fallback import (
    _record_term_stats,
    ensure_canonical_cache,
)
from app.runtime.distributed_scheduler import DistributedSlotScheduler
from app.runtime.models import GenerationProvenance
from app.runtime.rag_runtime import RagRuntime


def _docker_ignored(rel_posix: str, rules: list[str]) -> bool:
    """Minimal evaluator for Docker BuildKit .dockerignore patterns (** and ! negations)."""
    ignored = False
    for raw in rules:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        neg = line.startswith("!")
        pat = (line[1:] if neg else line).rstrip("/")
        if pat == "**":
            matched = True
        elif "**/" in pat:
            # Handle **/foo or prefix/**/suffix
            parts = pat.split("**/")
            if len(parts) == 2 and parts[0] == "":
                matched = any(
                    fnmatch.fnmatch(seg, parts[1])
                    for seg in rel_posix.split("/")
                ) or fnmatch.fnmatch(rel_posix, pat)
            elif len(parts) == 2:
                prefix, suffix = parts
                matched = rel_posix.startswith(prefix) and (
                    rel_posix[len(prefix) :] == suffix
                    or fnmatch.fnmatch(rel_posix[len(prefix) :], suffix)
                    or any(
                        fnmatch.fnmatch("/".join(rel_posix[len(prefix) :].split("/")[i:]), suffix)
                        for i in range(len(rel_posix[len(prefix) :].split("/")))
                    )
                )
            else:
                matched = fnmatch.fnmatch(rel_posix, pat)
        else:
            matched = (
                rel_posix == pat
                or rel_posix.startswith(pat + "/")
                or fnmatch.fnmatch(rel_posix, pat)
            )
        if matched:
            ignored = not neg
    return ignored


def test_dockerfile_dockerignore_keeps_projection_and_latex_allowlist():
    ignore_path = Path(__file__).resolve().parents[1] / "Dockerfile.dockerignore"
    rules = ignore_path.read_text(encoding="utf-8").splitlines()
    assert not _docker_ignored("services/rag/idp/canonical/projection.py", rules)
    assert not _docker_ignored("services/rag/generation/contracts/latex_allowlist.json", rules)
    assert not _docker_ignored("services/ai/app/main.py", rules)
    assert not _docker_ignored("packages/service-auth/pyproject.toml", rules)
    assert _docker_ignored("apps/web/package.json", rules)
    assert _docker_ignored("services/ai/.env", rules)


def test_app_error_code_and_export_drafts_batch_partial_failure(sqlite_db, ai_service_auth):
    assert AppError(403).code == "FORBIDDEN"
    assert AppError(409).code == "CONFLICT"
    assert AppError(999).code == "HTTP_ERROR"

    school_id, class_id, teacher_id = uuid4(), uuid4(), uuid4()
    doc_id, ver_id, receipt_id = uuid4(), uuid4(), uuid4()
    job_id, accepted_id, pending_review_id = uuid4(), uuid4(), uuid4()

    with sqlite_db.SessionLocal.begin() as session:
        session.add(
            QuizJob(
                id=job_id,
                school_id=school_id,
                class_id=class_id,
                requested_by=teacher_id,
                status=JobStatus.COMPLETED,
                spec_json={"scope": [{"document_version_id": str(ver_id), "section_paths": []}]},
                total_items=2,
                completed_items=2,
            )
        )
        ev = [{"source_id": str(ver_id), "quote": "Câu trích.", "source_spans": [[0, 10]]}]
        item = {
            "type": "single_choice",
            "stem": "Câu hỏi?",
            "correct_answer": "Đúng",
            "distractors": [{"text": "Sai 1", "misconception": "A"}, {"text": "Sai 2", "misconception": "B"}],
            "explanation": "Giải thích.",
            "evidence": ev,
        }
        session.add_all(
            [
                QuizItemDraft(
                    id=pending_review_id,
                    quiz_job_id=job_id,
                    slot_id="r0-0",
                    status=DraftStatus.PASSED,
                    level="biet",
                    item_json=item,
                    seed=1,
                ),
                QuizItemDraft(
                    id=accepted_id,
                    quiz_job_id=job_id,
                    slot_id="r0-1",
                    status=DraftStatus.ACCEPTED,
                    reviewer_id=teacher_id,
                    level="biet",
                    item_json=item,
                    seed=2,
                ),
            ]
        )

    def upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path == f"/internal/v1/classes/{class_id}/access":
            return httpx.Response(
                200,
                json={
                    "allowed": True,
                    "class_id": str(class_id),
                    "user_id": str(teacher_id),
                    "action": request.url.params["action"],
                    "school_id": str(school_id),
                    "class_status": "ACTIVE",
                    "teaching_role": "PRIMARY",
                },
            )
        if request.url.path == f"/internal/v1/classes/{class_id}/documents/active-grants":
            return httpx.Response(
                200,
                json={
                    "class_id": str(class_id),
                    "school_id": str(school_id),
                    "grants": [
                        {
                            "document_id": str(doc_id),
                            "document_version_id": str(ver_id),
                            "source_id": str(ver_id),
                        }
                    ],
                },
            )
        if request.url.path == "/internal/test/export":
            return httpx.Response(
                201,
                json={
                    "class_id": str(class_id),
                    "school_id": str(school_id),
                    "idempotency_key": request.headers["Idempotency-Key"],
                    "learning_item_id": str(receipt_id),
                },
            )
        return httpx.Response(404)

    settings = Settings(
        core_service_key="core-key",
        core_api_url="http://core.test",
        document_mode="http",
        document_api_url="http://document.test",
        document_service_key="doc-key",
        learning_mode="http",
        learning_api_url="http://learning.test",
        learning_service_key="learn-key",
        learning_quiz_export_path="/internal/test/export",
        **ai_service_auth,
    )
    user = CurrentUser(id=teacher_id, school_id=school_id, roles=("LECTURER",), status="ACTIVE")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as http:
            return await quiz_service.export_drafts_batch(
                sqlite_db,
                CoreClient(http, settings),
                HttpDocumentClient(http, settings),
                HttpLearningClient(http, settings),
                user,
                class_id,
                job_id,
                [pending_review_id, accepted_id],
                "corr-batch",
            )

    res = asyncio.run(run())
    assert res["exported"] == 1
    assert res["failed"] == 1
    assert res["results"][0]["draft_id"] == pending_review_id
    assert res["results"][0]["ok"] is False
    assert res["results"][0]["error_code"] == "CONFLICT"
    assert res["results"][1]["draft_id"] == accepted_id
    assert res["results"][1]["ok"] is True


def test_settings_inline_execution_default_and_worker_llm_slots():
    assert Settings(ai_environment="service").ai_inline_quiz_execution is False
    assert Settings(ai_environment="local_dev").ai_inline_quiz_execution is True
    assert Settings(ai_environment="service", ai_inline_quiz_execution=True).ai_inline_quiz_execution is True

    api_settings = Settings(
        ai_environment="service",
        llama_mode="openai_compatible",
        llm_api_base="https://openrouter.ai/api/v1",
        llm_api_key="sk-test",
        llm_openrouter_provider="openai/flex",
        llm_openrouter_service_tier="flex",
        llm_openrouter_max_prompt_price=2.5,
        llm_openrouter_max_completion_price=15.0,
        ai_llm_slots=6,
    )
    assert api_settings.effective_llm_slots == 6
    assert api_settings.effective_worker_llm_slots == 2
    assert (
        Settings(
            ai_environment="service",
            llama_mode="openai_compatible",
            llm_api_base="https://openrouter.ai/api/v1",
            llm_api_key="sk-test",
            llm_openrouter_provider="openai/flex",
            llm_openrouter_service_tier="flex",
            llm_openrouter_max_prompt_price=2.5,
            llm_openrouter_max_completion_price=15.0,
            ai_llm_slots=8,
            ai_worker_llm_slots=4,
        ).effective_worker_llm_slots
        == 4
    )
    with pytest.raises(ValueError, match="only 1 slot"):
        Settings(
            llama_mode="local",
            llama_url="http://127.0.0.1:8080",
            llama_model_path="m.gguf",
            llama_server_path="llama-server",
            llama_model_repo="org/repo",
            llama_model_revision="r1",
            llama_model_variant="q4",
            llama_model_sha256="a" * 64,
            ai_worker_llm_slots=2,
        )


def test_distributed_slot_scheduler_cross_process_priority_timeout_and_cancel():
    class InMemoryBackend:
        def __init__(self):
            self.lock = Lock()
            self.gate_count = 0
            self.held_slots: set[int] = set()

        def acquire_interactive_gate(self) -> None:
            with self.lock:
                self.gate_count += 1

        def release_interactive_gate(self) -> None:
            with self.lock:
                self.gate_count = max(0, self.gate_count - 1)

        def is_interactive_gate_free(self) -> bool:
            with self.lock:
                return self.gate_count == 0

        def try_acquire_slot(self, slot_index: int) -> bool:
            with self.lock:
                if slot_index in self.held_slots:
                    return False
                self.held_slots.add(slot_index)
                return True

        def release_slot(self, slot_index: int) -> None:
            with self.lock:
                self.held_slots.discard(slot_index)

        def close(self) -> None:
            pass

    backend = InMemoryBackend()
    api_sched = DistributedSlotScheduler(1, backend, poll_interval=0.01)
    worker_sched = DistributedSlotScheduler(1, backend, poll_interval=0.01)

    order: list[str] = []
    p2_holding = Event()
    p0_queued = Event()
    p2_second_queued = Event()
    release_p2 = Event()

    def run_p2_first():
        with worker_sched.slot(P2_BACKGROUND, timeout=2.0):
            order.append("p2_first")
            p2_holding.set()
            release_p2.wait(2.0)

    def run_p2_second():
        p2_holding.wait(2.0)
        p0_queued.wait(2.0)
        p2_second_queued.set()
        with worker_sched.slot(P2_BACKGROUND, timeout=2.0):
            order.append("p2_second")

    def run_p0():
        p2_holding.wait(2.0)
        # Signal before entering slot so worker's second P2 is guaranteed to contest P0.
        p0_queued.set()
        with api_sched.slot(P0_INTERACTIVE, timeout=2.0):
            order.append("p0")

    t1 = Thread(target=run_p2_first)
    t2 = Thread(target=run_p2_second)
    t3 = Thread(target=run_p0)
    t1.start()
    t2.start()
    t3.start()
    assert p2_second_queued.wait(2.0)
    time.sleep(0.05)  # allow both waiters to enqueue before releasing slot 0
    release_p2.set()
    for t in (t1, t2, t3):
        t.join(timeout=3.0)
    assert order == ["p2_first", "p0", "p2_second"]
    assert backend.held_slots == set()
    assert backend.is_interactive_gate_free()

    # Timeout and cancellation checks.
    with worker_sched.slot(P2_BACKGROUND, timeout=1.0):
        with pytest.raises(SchedulerBusy), api_sched.slot(P0_INTERACTIVE, timeout=0.03):
            pass
        cancel_ev = Event()
        cancel_ev.set()
        with (
            pytest.raises(SlotCancelled),
            api_sched.slot(P0_INTERACTIVE, timeout=1.0, cancelled=cancel_ev),
        ):
            pass
    assert backend.held_slots == set()
    assert backend.is_interactive_gate_free()


def test_recover_stale_state_caps_oom_retries(sqlite_db):
    from datetime import UTC, datetime, timedelta

    stale_ts = datetime.now(UTC) - timedelta(seconds=600)
    job_requeue, job_exhausted = uuid4(), uuid4()
    with sqlite_db.SessionLocal.begin() as session:
        session.add_all(
            [
                QuizJob(
                    id=job_requeue,
                    school_id=uuid4(),
                    class_id=uuid4(),
                    requested_by=uuid4(),
                    status=JobStatus.RUNNING,
                    transient_retries=0,
                    spec_json={},
                    updated_at=stale_ts,
                ),
                QuizJob(
                    id=job_exhausted,
                    school_id=uuid4(),
                    class_id=uuid4(),
                    requested_by=uuid4(),
                    status=JobStatus.RUNNING,
                    transient_retries=2,
                    spec_json={},
                    updated_at=stale_ts,
                ),
            ]
        )

    res = worker.recover_stale_state(sqlite_db, stale_after_seconds=300, max_job_recoveries=2)
    assert res == {"stale_messages": 0, "recovered_jobs": 1}
    with sqlite_db.SessionLocal() as session:
        requeued = session.get(QuizJob, job_requeue)
        exhausted = session.get(QuizJob, job_exhausted)
        assert requeued.status == JobStatus.QUEUED and requeued.transient_retries == 1
        assert exhausted.status == JobStatus.FAILED and exhausted.error_code == "JOB_RECOVERY_EXHAUSTED"


def test_run_worker_decoupled_loops_index_unblocked_by_slow_quiz(sqlite_db, monkeypatch):
    quiz_started = asyncio.Event()
    quiz_release = asyncio.Event()
    counts = {"index": 0, "export": 0}

    async def slow_quiz(*_a, **_kw):
        quiz_started.set()
        await quiz_release.wait()
        return 0, 0

    async def fast_index(*_a, **_kw):
        counts["index"] += 1

    async def fast_export(*_a, **_kw):
        counts["export"] += 1
        return {"exports_sent": 0, "exports_blocked": 0, "exports_failed": 0}

    monkeypatch.setattr(worker, "Database", lambda _cfg: sqlite_db)
    monkeypatch.setattr(worker, "run_quiz_step", slow_quiz)
    monkeypatch.setattr(worker, "run_index_step", fast_index)
    monkeypatch.setattr(worker, "run_export_step", fast_export)

    cfg = Settings(
        ai_environment="local_dev",
        ai_database_url="postgresql+psycopg://u:p@127.0.0.1/test",
        ai_worker_poll_seconds=0.01,
    )

    async def run():
        task = asyncio.create_task(worker.run_worker(cfg, once=False))
        await asyncio.wait_for(quiz_started.wait(), timeout=2.0)
        for _ in range(150):
            if counts["index"] >= 2 and counts["export"] >= 2:
                break
            await asyncio.sleep(0.02)
        assert counts["index"] >= 2
        assert counts["export"] >= 2
        quiz_release.set()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())


def test_index_build_backoff_exhaustion_deterministic_lease_and_put_eviction(sqlite_db, tmp_path):
    doc_id, ver_bad, ver_ready = uuid4(), uuid4(), uuid4()
    gen_ready = uuid4()

    with sqlite_db.SessionLocal.begin() as session:
        request_build(session, ver_bad, document_id=doc_id, canonical_sha256="a" * 64)
        session.add(
            IndexedDocumentVersion(
                document_version_id=ver_ready,
                document_id=doc_id,
                status=IndexStatus.READY,
                corpus_generation_id=gen_ready,
                artifact_path=str(tmp_path / str(gen_ready)),
                source_sha256="b" * 64,
            )
        )
        session.flush()
        request_build(session, ver_ready, document_id=doc_id, canonical_sha256="b" * 64)

    claim = claim_rebuild(sqlite_db, 60)
    assert claim is not None and claim[1] == ver_bad
    _, _, lease1, req_at = claim

    # Renewing lease with matching token extends lease; stale lease returns None.
    renewed = renew_build_lease(sqlite_db, ver_bad, lease1, 120)
    assert renewed is not None and renewed != lease1
    assert renew_build_lease(sqlite_db, ver_bad, lease1, 120) is None

    # Attempt 1 transient failure -> retry scheduled (not exhausted).
    exhausted1 = record_build_attempt_failure(
        sqlite_db, ver_bad, renewed, requested_at=req_at, max_attempts=2, base_backoff_seconds=60
    )
    assert exhausted1 is False
    with sqlite_db.SessionLocal() as session:
        row = session.get(IndexedDocumentVersion, ver_bad)
        assert row.build_attempts == 1
        assert row.retry_after is not None
        assert row.error_code == "INDEX_BUILD_FAILED"
        current_lease = row.retry_after

    # Attempt 2 reaches max_attempts=2 -> marked INDEX_BUILD_EXHAUSTED and dequeued.
    exhausted2 = record_build_attempt_failure(
        sqlite_db, ver_bad, current_lease, requested_at=req_at, max_attempts=2, base_backoff_seconds=60
    )
    assert exhausted2 is True
    with sqlite_db.SessionLocal() as session:
        row = session.get(IndexedDocumentVersion, ver_bad)
        assert row.error_code == "INDEX_BUILD_EXHAUSTED"
        assert row.build_requested_at is None and row.retry_after is None

    # New explicit build request resets build_attempts=0; clear queue flag afterwards so ver_det claims next.
    with sqlite_db.SessionLocal.begin() as session:
        request_build(session, ver_bad, document_id=doc_id, canonical_sha256="c" * 64)
    with sqlite_db.SessionLocal.begin() as session:
        bad_row = session.get(IndexedDocumentVersion, ver_bad)
        assert bad_row.build_attempts == 0
        bad_row.build_requested_at = None

    # READY row failure never overwrites READY publication.
    claim_r = claim_rebuild(sqlite_db, 60)
    assert claim_r is not None and claim_r[1] == ver_ready
    record_build_attempt_failure(
        sqlite_db, ver_ready, claim_r[2], requested_at=claim_r[3], max_attempts=1
    )
    with sqlite_db.SessionLocal() as session:
        ready_row = session.get(IndexedDocumentVersion, ver_ready)
        assert ready_row.status == IndexStatus.READY
        assert ready_row.corpus_generation_id == gen_ready
        assert ready_row.error_code is None

    # Deterministic ValueError in retry_next_index marks INDEX_BUILD_INVALID without crashing loop.
    class StubEnc:
        class C:
            identity: ClassVar[dict] = {"kind": "test_words", "unit": "tokens", "version": 1}

            def count(self, t):
                return max(1, len(t.split()))

        counter = C()
        identity: ClassVar[dict] = {
            "adapter": "test-stub-bge",
            "dimension": 4,
            "passage_prefix": "",
        }

        def encode(self, texts, **_k):
            vectors = np.ones((len(texts), 4), dtype=np.float32)
            vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
            return vectors, {"items": len(texts)}

    ver_det = uuid4()
    with sqlite_db.SessionLocal.begin() as session:
        request_build(session, ver_det, document_id=doc_id, canonical_sha256="d" * 64)

    class BrokenDoc:
        async def canonical_artifact(self, _g, _c):
            return {
                "schema_version": "idp-canonical-1",
                "pages": [{"page_number": 1, "blocks": [{"type": "Text", "text": "Nội dung hợp lệ."}]}],
            }

    settings = Settings(
        ai_environment="local_dev",
        ai_index_root=tmp_path,
        document_mode="http",
        ai_embedding_model_path=tmp_path / "m.onnx",
        ai_embedding_tokenizer_path=tmp_path / "t.json",
        ai_embedding_repo="r",
        ai_embedding_revision="1",
        ai_embedding_variant="v",
    )
    runtime = RagRuntime(settings)
    runtime.encoder = lambda: StubEnc()  # type: ignore[method-assign]
    import app.modules.indexing.builder as builder_mod

    orig_build = builder_mod.build_corpus
    builder_mod.build_corpus = lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("bad markdown"))
    try:
        asyncio.run(retry_next_index(sqlite_db, runtime, BrokenDoc(), "corr-det"))  # type: ignore[arg-type]
    finally:
        builder_mod.build_corpus = orig_build
    with sqlite_db.SessionLocal() as session:
        det_row = session.get(IndexedDocumentVersion, ver_det)
        assert det_row.error_code == "INDEX_BUILD_INVALID"
        assert det_row.build_requested_at is None
    asyncio.run(runtime.close())

    # PUT /internal/v1/document-versions/{id}/index evicts canonical records and previous retriever.
    gen1, gen2 = uuid4(), uuid4()
    ver_put = uuid4()
    src = TextDocument(str(ver_put), "# H1\n\nNội dung bài học vật lý.")
    src_sha = "e" * 64
    from hashlib import sha256

    src_sha = sha256(src.text.encode()).hexdigest()
    build_corpus([src], tmp_path / str(gen1), encoder=StubEnc(), source_projection=PROJECTION_VERSION)
    build_corpus([src], tmp_path / str(gen2), encoder=StubEnc(), source_projection=PROJECTION_VERSION)
    with sqlite_db.SessionLocal.begin() as session:
        session.add(
            IndexedDocumentVersion(
                document_version_id=ver_put,
                document_id=doc_id,
                status=IndexStatus.READY,
                corpus_generation_id=gen1,
                artifact_path=str(tmp_path / str(gen1)),
                source_sha256=src_sha,
            )
        )
    app = create_app(
        Settings(
            ai_internal_service_secret="int-key",
            ai_index_root=tmp_path,
        )
    )
    with TestClient(app) as client:
        app.state.database = sqlite_db
        app.state.runtime.encoder = lambda: StubEnc()  # type: ignore[method-assign]
        app.state.runtime.store_canonical_records(ver_put, [{"page": 1, "text": "stale canonical"}])
        app.state.runtime.store_retriever(gen1, SimpleNamespace(reranker=None))  # type: ignore[arg-type]
        app.state.runtime.mark_index_needs_rebuild(ver_put, doc_id)
        resp = client.put(
            f"/internal/v1/document-versions/{ver_put}/index",
            json={
                "source_id": str(ver_put),
                "source_sha256": src_sha,
                "generation_id": str(gen2),
                "expected_generation_id": str(gen1),
            },
            headers={"X-Service-Key": "int-key"},
        )
        assert resp.status_code == 204
        assert not app.state.runtime.has_canonical_records(ver_put)
        assert ver_put not in app.state.runtime.versions_needing_rebuild()
        with app.state.runtime._retriever_lock:
            assert gen1 not in app.state.runtime._retrievers
            assert gen2 in app.state.runtime._retrievers


def test_co_lecturer_teacher_library_isolation_and_paper_approved_by(sqlite_db, ai_service_auth):
    school_id, class_id = uuid4(), uuid4()
    teacher_a, teacher_b = uuid4(), uuid4()
    doc_cls, ver_cls = uuid4(), uuid4()
    doc_lib, ver_lib = uuid4(), uuid4()
    exported_papers: list[dict] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/internal/v1/auth/introspect":
            token = json.loads(request.content)["token"]
            uid = teacher_a if token == "tok-a" else teacher_b
            return httpx.Response(
                200,
                json={
                    "active": True,
                    "user": {"id": str(uid), "school_id": str(school_id), "roles": ["LECTURER"], "status": "ACTIVE"},
                },
            )
        if path == f"/internal/v1/classes/{class_id}/access":
            uid = request.url.params["user_id"]
            role = "PRIMARY" if uid == str(teacher_a) else "ASSISTING"
            return httpx.Response(
                200,
                json={
                    "allowed": True,
                    "class_id": str(class_id),
                    "user_id": uid,
                    "action": request.url.params["action"],
                    "school_id": str(school_id),
                    "class_status": "ACTIVE",
                    "teaching_role": role,
                },
            )
        if path == f"/internal/v1/classes/{class_id}/documents/active-grants":
            owner = request.url.params.get("owner_user_id")
            items = [
                {
                    "document_id": str(doc_cls),
                    "school_id": str(school_id),
                    "title": "Class Textbook",
                    "format": "PDF",
                    "serving_version_id": str(ver_cls),
                    "serving_version_number": 1,
                    "access_scope": "CLASS_GRANT",
                }
            ]
            if owner == str(teacher_a):
                items.append(
                    {
                        "document_id": str(doc_lib),
                        "school_id": str(school_id),
                        "title": "Private Lib",
                        "format": "PDF",
                        "serving_version_id": str(ver_lib),
                        "serving_version_number": 1,
                        "access_scope": "TEACHER_LIBRARY",
                    }
                )
            return httpx.Response(200, json={"class_id": str(class_id), "items": items})
        if path == "/internal/v1/exam-papers/import":
            body = json.loads(request.content)
            exported_papers.append(body)
            return httpx.Response(
                201,
                json={
                    "class_id": body["class_id"],
                    "school_id": body["school_id"],
                    "idempotency_key": body["idempotency_key"],
                    "activity_id": str(uuid4()),
                    "version_id": str(uuid4()),
                    "target_kind": body["target_kind"],
                    "question_count": len(body["items"]),
                    "learning_item_ids": [str(uuid5(NAMESPACE_URL, f"i:{i}")) for i in range(len(body["items"]))],
                },
            )
        return httpx.Response(404)

    job_lib, job_cls = uuid4(), uuid4()
    draft_lib, draft_cls_1, draft_cls_2 = uuid4(), uuid4(), uuid4()
    ev_lib = [{"source_id": str(ver_lib), "quote": "q", "source_spans": [[0, 1]]}]
    ev_cls = [{"source_id": str(ver_cls), "quote": "q", "source_spans": [[0, 1]]}]
    base_item = {
        "type": "single_choice",
        "stem": "Câu hỏi mẫu?",
        "correct_answer": "A",
        "distractors": [{"text": "B", "misconception": "m1"}, {"text": "C", "misconception": "m2"}],
        "explanation": "Vì A.",
    }
    with sqlite_db.SessionLocal.begin() as session:
        session.add_all(
            [
                QuizJob(
                    id=job_lib,
                    school_id=school_id,
                    class_id=class_id,
                    requested_by=teacher_a,
                    status=JobStatus.QUEUED,
                    spec_json={"scope": [{"document_version_id": str(ver_lib), "section_paths": []}]},
                    total_items=1,
                    completed_items=1,
                ),
                QuizJob(
                    id=job_cls,
                    school_id=school_id,
                    class_id=class_id,
                    requested_by=teacher_a,
                    status=JobStatus.COMPLETED,
                    spec_json={"scope": [{"document_version_id": str(ver_cls), "section_paths": []}]},
                    total_items=2,
                    completed_items=2,
                ),
                QuizItemDraft(
                    id=draft_lib,
                    quiz_job_id=job_lib,
                    slot_id="r0-0",
                    status=DraftStatus.PASSED,
                    level="biet",
                    item_json={**base_item, "evidence": ev_lib},
                    seed=1,
                ),
                QuizItemDraft(
                    id=draft_cls_1,
                    quiz_job_id=job_cls,
                    slot_id="r0-0",
                    status=DraftStatus.ACCEPTED,
                    reviewer_id=teacher_a,
                    level="biet",
                    item_json={**base_item, "evidence": ev_cls},
                    seed=2,
                ),
                QuizItemDraft(
                    id=draft_cls_2,
                    quiz_job_id=job_cls,
                    slot_id="r0-1",
                    status=DraftStatus.ACCEPTED,
                    reviewer_id=teacher_a,
                    level="biet",
                    item_json={**base_item, "evidence": ev_cls},
                    seed=3,
                ),
            ]
        )

    settings = Settings(
        core_service_key="core-key",
        core_api_url="http://core.test",
        document_mode="http",
        document_api_url="http://document.test",
        document_service_key="doc-key",
        learning_mode="http",
        learning_api_url="http://learning.test",
        learning_service_key="learn-key",
        **ai_service_auth,
    )
    app = create_app(settings)
    hdr_a = {"Authorization": "Bearer tok-a"}
    hdr_b = {"Authorization": "Bearer tok-b"}

    with TestClient(app) as client:
        http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
        app.state.database = sqlite_db
        app.state.core = CoreClient(http, settings)
        app.state.document = HttpDocumentClient(http, settings)
        app.state.learning = HttpLearningClient(http, settings)
        try:
            cancel_ev = Event()
            app.state.runtime.cancellations._running[job_lib] = cancel_ev
            base = f"/api/v1/classes/{class_id}/quiz"

            # Co-lecturer B cannot see, get, cancel, list drafts, review, export, or regenerate A's TEACHER_LIBRARY job.
            listed_b = client.get(f"{base}/jobs", headers=hdr_b).json()
            assert [j["id"] for j in listed_b] == [str(job_cls)]
            assert client.get(f"{base}/jobs/{job_lib}", headers=hdr_b).status_code == 403
            assert client.post(f"{base}/jobs/{job_lib}/cancel", headers=hdr_b).status_code == 403
            assert not cancel_ev.is_set()
            assert client.get(f"{base}/jobs/{job_lib}/items", headers=hdr_b).status_code == 403
            assert (
                client.post(
                    f"{base}/items/{draft_lib}/review",
                    headers=hdr_b,
                    json={"decision": "reject", "reason": "ambiguous"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    f"{base}/jobs/{job_lib}/review-batch",
                    headers=hdr_b,
                    json={"draft_ids": [str(draft_lib)], "decision": "reject", "reason": "ambiguous"},
                ).status_code
                == 403
            )
            assert (
                client.post(
                    f"{base}/jobs/{job_lib}/export-batch",
                    headers=hdr_b,
                    json={"draft_ids": [str(draft_lib)]},
                ).status_code
                == 403
            )
            assert (
                client.post(f"{base}/jobs/{job_lib}/export-paper", headers=hdr_b, json={}).status_code
                == 403
            )
            app.state.runtime.cancellations._running.pop(job_lib, None)

            # A still sees both jobs.
            listed_a = client.get(f"{base}/jobs", headers=hdr_a).json()
            assert {j["id"] for j in listed_a} == {str(job_lib), str(job_cls)}

            # B exports CLASS_GRANT paper reviewed solely by A -> approved_by must be A!
            exp1 = client.post(
                f"{base}/jobs/{job_cls}/export-paper",
                headers=hdr_b,
                json={"title": "Đề chung", "idempotency_key": str(uuid4())},
            )
            assert exp1.status_code == 200
            assert exported_papers[-1]["approved_by"] == str(teacher_a)

            # Re-edit draft_cls_2 by B so reviewers are {A, B} -> exporter B is recorded.
            with sqlite_db.SessionLocal.begin() as session:
                d2 = session.get(QuizItemDraft, draft_cls_2)
                d2.reviewer_id = teacher_b
                d2.status = DraftStatus.ACCEPTED
                d2.learning_item_id = None
            exp2 = client.post(
                f"{base}/jobs/{job_cls}/export-paper",
                headers=hdr_b,
                json={"title": "Đề 2 người duyệt", "idempotency_key": str(uuid4())},
            )
            assert exp2.status_code == 200
            assert exported_papers[-1]["approved_by"] == str(teacher_b)
        finally:
            client.portal.call(http.aclose)


def test_proposal_request_accepts_all_5_item_types():
    from app.modules.quiz.router import ProposalRequest

    req = ProposalRequest(
        scope=[{"document_version_id": str(uuid4())}],
        total=10,
        item_types=["single_choice", "multiple_choice", "true_false_4", "short_answer", "short_essay"],
    )
    assert len(req.item_types or ()) == 5


def test_redaction_filter_unexpected_error_and_telemetry_endpoint():
    redact = RedactionFilter()
    for ev in ("idle_models_unloaded", "tutor_turn_failed", "index_build_inline_failed"):
        rec = logging.LogRecord("app.ai", 30, "", 0, ev, ("secret",), None)
        rec.error_type = "RuntimeError"
        assert redact.filter(rec)
        assert rec.args == ()
        assert "RuntimeError" in rec.safe_suffix

    app = create_app(Settings(ai_internal_service_secret="telemetry-secret"))

    @app.get("/boom")
    async def boom():
        raise RuntimeError("sensitive text")

    records: list[logging.LogRecord] = []

    class CaptureHandler(logging.Handler):
        def emit(self, record):
            if redact.filter(record):
                records.append(record)

    handler = CaptureHandler()
    ai_logger = logging.getLogger("app.ai")
    ai_logger.addHandler(handler)
    try:
        with TestClient(app) as client:
            assert client.get("/boom").status_code == 500
            assert any(
                r.msg == "request_failed" and getattr(r, "error_type", None) == "RuntimeError"
                for r in records
            )
            assert client.get("/internal/v1/telemetry/tutor").status_code == 401
            snap = client.get(
                "/internal/v1/telemetry/tutor",
                headers={"X-Service-Key": "telemetry-secret"},
            )
            assert snap.status_code == 200
            assert "turns_recorded" in snap.json()
    finally:
        ai_logger.removeHandler(handler)


def test_ensure_canonical_cache_holds_models_explain_bounds_and_source_cache(
    sqlite_db, tmp_path, monkeypatch
):
    school_id, class_id = uuid4(), uuid4()
    grant = ActiveGrant(document_id=uuid4(), document_version_id=uuid4(), source_id="s-1")
    snapshot = GrantSnapshot(class_id=class_id, school_id=school_id, grants=(grant,))

    settings = Settings(ai_environment="local_dev", ai_model_idle_unload_seconds=1.0)
    runtime = RagRuntime(settings)
    runtime._encoder = object()  # type: ignore[assignment]
    runtime._encoder_last_used = time.monotonic() - 100.0
    unload_during_load: list[dict] = []

    def spy_active_corpora(_db, rt, _snap):
        unload_during_load.append(rt.maybe_unload_idle_models(idle_seconds=1.0))
        return iter([])

    monkeypatch.setattr(canonical_fallback, "active_corpora", spy_active_corpora)

    class StubDoc:
        async def canonical_artifact(self, _g, _c):
            return None

    asyncio.run(ensure_canonical_cache(sqlite_db, runtime, StubDoc(), snapshot, "corr-hold"))
    assert unload_during_load == [{"encoder": False, "reranker": False}]
    assert runtime._encoder is not None
    asyncio.run(runtime.close())

    # explain-mistake rejects >4000 char question with 422 & persists provenance when DB exists.
    app = create_app(
        Settings(
            ai_internal_service_secret="learn-int",
            llama_mode="local",
            llama_model_path="m.gguf",
            llama_server_path="llama-server",
            llama_model_repo="r",
            llama_model_revision="1",
            llama_model_variant="q",
            llama_model_sha256="a" * 64,
        )
    )
    gen_dir = tmp_path / str(uuid4())
    gen_dir.mkdir()
    quote = "Nước sôi ở 100 độ C."
    src_text = f"1. {quote}"
    load_calls = 0

    def fake_load_bundle(_dir):
        nonlocal load_calls
        load_calls += 1
        return {"sources": {grant.source_id: src_text}}

    monkeypatch.setattr(corpora, "load_index_bundle", fake_load_bundle)
    # Force corpora use_cache test directly via _DEFAULT_LOAD_INDEX_BUNDLE path:
    orig_default = corpora._DEFAULT_LOAD_INDEX_BUNDLE
    monkeypatch.setattr(corpora, "_DEFAULT_LOAD_INDEX_BUNDLE", fake_load_bundle)
    with sqlite_db.SessionLocal.begin() as session:
        session.add(
            IndexedDocumentVersion(
                document_version_id=grant.document_version_id,
                document_id=grant.document_id,
                status=IndexStatus.READY,
                corpus_generation_id=UUID(gen_dir.name),
                artifact_path=str(gen_dir),
                source_sha256="f" * 64,
            )
        )

    with TestClient(app) as client:
        app.state.database = sqlite_db
        app.state.document.active_grants = AsyncMock(return_value=snapshot)
        app.state.runtime.settings = Settings(
            ai_internal_service_secret="learn-int",
            ai_index_root=tmp_path,
            llama_mode="local",
            llama_model_path="m.gguf",
            llama_server_path="llama-server",
            llama_model_repo="r",
            llama_model_revision="1",
            llama_model_variant="q",
            llama_model_sha256="a" * 64,
        )
        # Skip manifest file check on disk so fake_load_bundle is exercised cleanly.
        monkeypatch.setattr(corpora, "corpus_is_compatible", lambda *_a, **_k: True)

        class FakeGen:
            context_tokens = 4096
            identity: ClassVar[dict] = {"model_sha256": "a" * 64}

            def count_messages(self, _m):
                return 64

            def generate(self, *_a, **_k):
                return {
                    "text": json.dumps(
                        {
                            "explanation": "Nước sôi tại 100 độ C ở áp suất chuẩn.",
                            "evidence": [{"id": "S1", "quote": quote}],
                        }
                    ),
                    "finish_reason": "stop",
                }

        app.state.runtime._pipeline = GroundedTaskPipeline(FakeGen())
        bad_payload = {
            "school_id": str(school_id),
            "class_id": str(class_id),
            "grade_level": 8,
            "question": "q" * 4001,
            "student_choice": "80",
            "correct_answer": "100",
            "misconception": "nhầm",
            "approved_explanation": quote,
            "pinned_evidence": [
                {
                    "source_id": grant.source_id,
                    "source_spans": [{"source_id": grant.source_id, "start": 3, "end": 3 + len(quote)}],
                }
            ],
        }
        assert (
            client.post("/internal/v1/explain-mistake", json=bad_payload, headers={"X-Service-Key": "learn-int"}).status_code
            == 422
        )
        ok_payload = {**bad_payload, "question": "Nước sôi ở bao nhiêu độ?"}
        for _ in range(2):
            r = client.post(
                "/internal/v1/explain-mistake", json=ok_payload, headers={"X-Service-Key": "learn-int"}
            )
            assert r.status_code == 200 and r.json()["fallback"] is False
        assert load_calls == 1  # second call reused cached source text
        with sqlite_db.SessionLocal() as session:
            assert len(session.scalars(select(GenerationProvenance)).all()) >= 2

        # invalidate_grants clears _record_term_stats LRU cache too.
        _record_term_stats("Định luật bảo toàn năng lượng trong cơ học")
        assert _record_term_stats.cache_info().currsize > 0
        with sqlite_db.SessionLocal() as session:
            invalidate_grants(session, app.state.runtime, grant.document_version_id)
        assert _record_term_stats.cache_info().currsize == 0
    monkeypatch.setattr(corpora, "_DEFAULT_LOAD_INDEX_BUNDLE", orig_default)
