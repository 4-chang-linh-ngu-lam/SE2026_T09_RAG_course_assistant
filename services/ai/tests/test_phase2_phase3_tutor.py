"""Phase 2 & Phase 3 integration tests for AI Tutor history, SSE status, mixed-class rerank, global BM25, and runtime hardening."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import ClassVar
from uuid import UUID, uuid4

import numpy as np
from rag.generation.policy.config import TutorConfig
from rag.generation.tasks.qa.step import StepSession
from rag.indexing.canonical_text import PROJECTION_VERSION
from rag.indexing.rag_corpus import TextDocument, build_corpus

from app.common.errors import AppError
from app.config import Settings
from app.integrations.core_client import CurrentUser
from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.indexing.models import IndexedDocumentVersion, IndexStatus
from app.modules.tutor import generation
from app.modules.tutor.models import (
    Conversation,
    Message,
    MessageRole,
    MessageStatus,
    TutorMode,
)
from app.modules.tutor.service import build_condense_history
from app.modules.tutor.streaming import TurnResult, stream_turn
from app.modules.tutor.telemetry import TutorTelemetry
from app.runtime.executor import RagExecutor
from app.runtime.rag_runtime import CancelRegistry, RagRuntime

CLASS_ID = UUID("00000000-0000-0000-0000-00000000c1a5")
SCHOOL_ID = UUID("00000000-0000-0000-0000-0000000005c0")


class _WordCounter:
    identity: ClassVar = {"kind": "test_words", "unit": "tokens", "version": 1}

    def count(self, text: str) -> int:
        return max(1, len(text.split()))


class _CountingEncoder:
    counter = _WordCounter()

    def __init__(self, *, sha: str = "a" * 64) -> None:
        self.identity = {
            "adapter": "test-stub-bge",
            "model_sha256": sha,
            "dimension": 16,
            "passage_prefix": "",
        }
        self.query_encode_calls = 0

    def encode(self, texts, **kwargs):
        if kwargs.get("role") == "query":
            self.query_encode_calls += 1
        vectors = np.ones((len(texts), 16), dtype=np.float32)
        vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
        return vectors, {"items": len(texts)}


class _ClassReranker:
    identity: ClassVar = {"kind": "class_reranker"}

    def __init__(self, prefer: str = "quang hợp") -> None:
        self.prefer = prefer
        self.calls = 0

    def score(self, _query, texts):
        self.calls += 1
        return (
            np.asarray(
                [10.0 if self.prefer in text.lower() else 0.1 for text in texts],
                dtype=np.float32,
            ),
            {"items": len(texts)},
        )


def _base_settings(**overrides) -> Settings:
    defaults = {
        "ai_environment": "local_dev",
        "ai_database_url": None,
        "core_api_url": "http://127.0.0.1:8000",
        "core_service_key": "core-secret",
        "ai_internal_service_secret": "ai-internal-secret",
        "document_mode": "disabled",
        "learning_mode": "disabled",
        "llama_mode": "disabled",
    }
    defaults.update(overrides)
    return Settings(**defaults)


class _Core:
    async def check_access(self, class_id, user, action, correlation_id):
        return SimpleNamespace(allowed=True, class_status="ACTIVE")


class _Learning:
    async def require_tutor_available(self, *_args):
        return None


class _Document:
    def __init__(self, snapshot: GrantSnapshot) -> None:
        self.snapshot = snapshot

    async def active_grants(self, *_args):
        return self.snapshot


def test_build_condense_history_skips_transient_refusals_and_paired_user_turn(sqlite_db):
    user_id = uuid4()
    conv_id = uuid4()
    t0 = datetime.now(UTC) - timedelta(minutes=10)
    with sqlite_db.SessionLocal.begin() as session:
        session.add(
            Conversation(
                id=conv_id,
                user_id=user_id,
                class_id=CLASS_ID,
                school_id=SCHOOL_ID,
                title="Ôn tập",
                default_mode=TutorMode.QUICK_QA,
                created_at=t0,
                updated_at=t0,
            )
        )
        rows = [
            Message(
                id=uuid4(),
                conversation_id=conv_id,
                role=MessageRole.USER,
                mode=TutorMode.QUICK_QA,
                status=MessageStatus.COMPLETED,
                content="Sóng cơ là gì?",
                created_at=t0 + timedelta(seconds=1),
            ),
            Message(
                id=uuid4(),
                conversation_id=conv_id,
                role=MessageRole.ASSISTANT,
                mode=TutorMode.QUICK_QA,
                status=MessageStatus.COMPLETED,
                rendered_payload_json={
                    "status": "answered",
                    "claims": [
                        {
                            "text": "Sóng cơ là dao động lan truyền trong môi trường.",
                            "basis": "source",
                            "citations": [{"source_id": "src-ok", "quote": "Sóng cơ là dao động lan truyền trong môi trường."}],
                        }
                    ],
                },
                created_at=t0 + timedelta(seconds=2),
            ),
            Message(
                id=uuid4(),
                conversation_id=conv_id,
                role=MessageRole.USER,
                mode=TutorMode.QUICK_QA,
                status=MessageStatus.COMPLETED,
                content="Bước sóng tính thế nào?",
                created_at=t0 + timedelta(seconds=3),
            ),
            Message(
                id=uuid4(),
                conversation_id=conv_id,
                role=MessageRole.ASSISTANT,
                mode=TutorMode.QUICK_QA,
                status=MessageStatus.COMPLETED,
                rendered_payload_json={
                    "status": "insufficient_evidence",
                    "refusal_reason": "deadline_exceeded",
                    "claims": [{"text": "Quá thời gian xử lý.", "basis": "general", "citations": []}],
                },
                created_at=t0 + timedelta(seconds=4),
            ),
            Message(
                id=uuid4(),
                conversation_id=conv_id,
                role=MessageRole.USER,
                mode=TutorMode.QUICK_QA,
                status=MessageStatus.COMPLETED,
                content="Nó truyền được trong chân không không?",
                created_at=t0 + timedelta(seconds=5),
            ),
            Message(
                id=uuid4(),
                conversation_id=conv_id,
                role=MessageRole.ASSISTANT,
                mode=TutorMode.QUICK_QA,
                status=MessageStatus.COMPLETED,
                rendered_payload_json={
                    "status": "insufficient_evidence",
                    "refusal_reason": "judge_unavailable",
                    "claims": [],
                },
                created_at=t0 + timedelta(seconds=6),
            ),
        ]
        session.add_all(rows)

    with sqlite_db.SessionLocal() as session:
        turns = build_condense_history(session, conv_id, frozenset({"src-ok"}))

    assert turns == [
        {"role": "user", "content": "Sóng cơ là gì?"},
        {"role": "assistant", "content": "Sóng cơ là dao động lan truyền trong môi trường."},
    ]


def test_stream_turn_emits_sse_status_events_and_records_terminal_once(sqlite_db):
    def _setup_runtime():
        terminal_calls: list[str] = []
        tel = SimpleNamespace(record_terminal=lambda outcome: terminal_calls.append(outcome))
        rt = SimpleNamespace(
            cancellations=CancelRegistry(),
            executor=RagExecutor(2, 3),
            settings=SimpleNamespace(ai_stale_operation_seconds=300, ai_dependency_timeout_seconds=3),
            canonical_records=lambda _vid, _sha=None: [],
            tutor_telemetry=tel,
        )
        return rt, terminal_calls

    def _new_conv(user):
        cid = uuid4()
        with sqlite_db.SessionLocal.begin() as session:
            session.add(
                Conversation(
                    id=cid,
                    user_id=user.id,
                    class_id=CLASS_ID,
                    school_id=SCHOOL_ID,
                    title="t",
                    default_mode=TutorMode.QUICK_QA,
                    created_at=datetime.now(UTC),
                    updated_at=datetime.now(UTC),
                )
            )
        return cid

    async def _parse_frames(chunks):
        frames = []
        for raw in chunks:
            text = raw.decode()
            lines = text.strip().splitlines()
            ev = lines[0].split("event: ", 1)[1]
            data = json.loads(lines[1].split("data: ", 1)[1])
            frames.append((ev, data))
        return frames

    user = CurrentUser(id=uuid4(), school_id=SCHOOL_ID, roles=("STUDENT",), status="ACTIVE")
    doc = _Document(GrantSnapshot(class_id=CLASS_ID, school_id=SCHOOL_ID, grants=()))

    # 1) Normal turn emits retrieving -> generating -> locating status events between start and message.
    async def run_normal():
        rt, terminal_calls = _setup_runtime()
        try:
            cid = _new_conv(user)

            def generate(*_a, on_status=None, **_k):
                on_status("retrieving")
                time.sleep(0.18)
                on_status("generating")
                time.sleep(0.18)
                return TurnResult(
                    rendered={
                        "status": "answered",
                        "claims": [{"text": "Nội dung bí mật bài học.", "basis": "general", "citations": []}],
                        "missing_parts": [],
                    },
                    provenance=[],
                )

            async def enrich(_res, _snap, canonical_records=None):
                del canonical_records

            chunks = [
                c
                async for c in stream_turn(
                    sqlite_db, rt, _Core(), doc, _Learning(), user, cid,
                    "Câu hỏi?", TutorMode.QUICK_QA, "corr-1", generate, enrich=enrich,
                )
            ]
            frames = await _parse_frames(chunks)
            assert frames[0][0] == "start"
            assert frames[-1][0] == "message"
            assert frames[-1][1]["status"] == "COMPLETED"
            stages = [d["stage"] for ev, d in frames if ev == "status"]
            assert stages == ["retrieving", "generating", "locating"]
            assert "verifying" not in stages
            status_dump = json.dumps([d for ev, d in frames if ev == "status"])
            assert "Nội dung bí mật" not in status_dump
            assert "Câu hỏi" not in status_dump
            assert terminal_calls == ["completed"]
        finally:
            await rt.executor.close()

    asyncio.run(run_normal())

    # 2) Early cancellation triggers record_terminal("stopped") once.
    async def run_early_cancel():
        rt, terminal_calls = _setup_runtime()
        try:
            cid = _new_conv(user)

            def generate(*_a, **_k):
                return TurnResult(rendered={"status": "answered", "claims": []})

            events = stream_turn(
                sqlite_db, rt, _Core(), doc, _Learning(), user, cid,
                "Câu hỏi?", TutorMode.QUICK_QA, "corr-2", generate,
            )
            first = await anext(events)
            mid = json.loads(first.decode().splitlines()[1].split("data: ", 1)[1])["message_id"]
            rt.cancellations.cancel(UUID(mid))
            rest = [c async for c in events]
            frames = await _parse_frames(rest)
            assert len(frames) == 1 and frames[0][0] == "message"
            assert frames[0][1]["status"] == "STOPPED"
            assert terminal_calls == ["stopped"]
        finally:
            await rt.executor.close()

    asyncio.run(run_early_cancel())

    # 3) Mid-turn error triggers record_terminal("failed") once.
    async def run_error():
        rt, terminal_calls = _setup_runtime()
        try:
            cid = _new_conv(user)

            def generate(*_a, **_k):
                raise RuntimeError("boom")

            chunks = [
                c
                async for c in stream_turn(
                    sqlite_db, rt, _Core(), doc, _Learning(), user, cid,
                    "Câu hỏi?", TutorMode.QUICK_QA, "corr-3", generate,
                )
            ]
            assert json.loads(chunks[-1].decode().splitlines()[1].split("data: ", 1)[1])["status"] == "FAILED"
            assert terminal_calls == ["failed"]
        finally:
            await rt.executor.close()

    asyncio.run(run_error())

    # 4) Client disconnect (aclose) triggers finally record_terminal("stopped") once.
    async def run_disconnect():
        rt, terminal_calls = _setup_runtime()
        try:
            cid = _new_conv(user)

            def generate(*_a, cancelled=None, **_k):
                assert cancelled is not None
                cancelled.wait(0.2)
                return TurnResult(rendered={"status": "answered", "claims": []})

            events = stream_turn(
                sqlite_db, rt, _Core(), doc, _Learning(), user, cid,
                "Câu hỏi?", TutorMode.QUICK_QA, "corr-4", generate,
            )
            await anext(events)
            await events.aclose()
            assert terminal_calls == ["stopped"]
        finally:
            await rt.executor.close()

    asyncio.run(run_disconnect())


def test_runtime_try_reranker_backoff_and_degraded_retriever_recovery(tmp_path, monkeypatch):
    enc = _CountingEncoder()
    doc_dir = tmp_path / "gen1"
    build_corpus(
        [TextDocument("src-1", "Phương trình dao động điều hòa x = A cos(wt + phi).")],
        doc_dir,
        encoder=enc,
        max_tokens=64,
        source_projection=PROJECTION_VERSION,
    )
    settings = _base_settings(
        ai_reranker_model_path=tmp_path / "rerank.onnx",
        ai_reranker_tokenizer_path=tmp_path / "tok.json",
        ai_reranker_repo="BAAI/bge-reranker-v2-m3",
        ai_reranker_revision="main",
        ai_reranker_variant="fp32",
    )
    runtime = RagRuntime(settings)
    gen_id = uuid4()
    reranker = _ClassReranker("dao động")
    calls = {"count": 0, "healthy": False}

    def fake_reranker():
        calls["count"] += 1
        if not calls["healthy"]:
            raise AppError(503)
        return reranker

    monkeypatch.setattr(runtime, "reranker", fake_reranker)

    try:
        # First failure starts 60s backoff; immediate second try skips without invoking reranker().
        assert runtime.try_reranker() is None
        assert runtime.try_reranker() is None
        assert calls["count"] == 1

        # Retriever loaded while degraded is cached under _degraded_retrievers.
        r1 = runtime.retriever(gen_id, doc_dir, encoder=enc)
        assert r1.reranker is None
        assert gen_id in runtime._degraded_retrievers

        # Direct store_retriever() (indexing/router.py & builder.py path) also tracks degraded state.
        gen_direct = uuid4()
        direct_degraded = SimpleNamespace(reranker=None)
        runtime.store_retriever(gen_direct, direct_degraded)  # type: ignore[arg-type]
        assert gen_direct in runtime._degraded_retrievers

        # Once backoff expires and reranker recovers, retriever() reloads cleanly with active reranker.
        calls["healthy"] = True
        runtime._reranker_failed_until = time.monotonic() - 1.0
        r2 = runtime.retriever(gen_id, doc_dir, encoder=enc)
        assert r2 is not r1
        assert r2.reranker is reranker
        assert gen_id not in runtime._degraded_retrievers
        r_direct = runtime.retriever(gen_direct, doc_dir, encoder=enc)
        assert r_direct is not direct_degraded
        assert r_direct.reranker is reranker
        assert gen_direct not in runtime._degraded_retrievers
    finally:
        asyncio.run(runtime.close())


def test_retrieve_records_mixed_class_global_bm25_profile_isolation_and_rebuild(sqlite_db, tmp_path, monkeypatch):
    enc_a = _CountingEncoder(sha="a" * 64)
    enc_b = _CountingEncoder(sha="b" * 64)
    reranker = _ClassReranker("quang hợp")

    doc1_id, ver1_id, gen1_id = uuid4(), uuid4(), uuid4()
    doc2_id, ver2_id, gen2_id = uuid4(), uuid4(), uuid4()
    doc3_id, ver3_id = uuid4(), uuid4()
    doc4_empty_id, ver4_empty_id = uuid4(), uuid4()
    root = tmp_path.resolve()
    dir1, dir2 = root / str(gen1_id), root / str(gen2_id)
    # Use rare term "quang hợp" in canonical doc3 vs common terms in indexed doc1.
    build_corpus(
        [TextDocument(str(ver1_id), "# Chương 1\n\nNăng lượng cơ học và thế năng trọng trường.\n")],
        dir1,
        encoder=enc_a,
        max_tokens=64,
        source_projection=PROJECTION_VERSION,
    )
    build_corpus(
        [TextDocument(str(ver2_id), "# Chương 2\n\nNăng lượng nhiệt và quang hợp ở lục lạp lá xanh.\n")],
        dir2,
        encoder=enc_a,
        max_tokens=64,
        source_projection=PROJECTION_VERSION,
    )

    with sqlite_db.SessionLocal.begin() as session:
        session.add_all(
            [
                IndexedDocumentVersion(
                    document_version_id=ver1_id,
                    corpus_generation_id=gen1_id,
                    source_sha256="a" * 64,
                    artifact_path=str(dir1),
                    status=IndexStatus.READY,
                ),
                IndexedDocumentVersion(
                    document_version_id=ver2_id,
                    corpus_generation_id=gen2_id,
                    source_sha256="b" * 64,
                    artifact_path=str(dir2),
                    status=IndexStatus.READY,
                ),
            ]
        )

    settings = _base_settings(ai_index_root=root)
    runtime = RagRuntime(settings)
    try:
        monkeypatch.setattr(runtime, "encoder", lambda: enc_a)
        monkeypatch.setattr(runtime, "reranker", lambda: reranker)

        # 1) Mixed-class (1 indexed + 1 unindexed canonical): skips single-doc rerank & reranks ONCE globally.
        canon_map = {
            ver3_id: [
                {
                    "source_id": str(ver3_id),
                    "document_name": "Sinh học 11",
                    "page": 5,
                    "section_path": ["Quang hợp"],
                    "text": "Quang hợp hấp thụ ánh sáng để tổng hợp chất hữu cơ.",
                    "chunk_index": 1,
                    "source_spans": [{"source_id": str(ver3_id), "start": 0, "end": 53}],
                }
            ],
            ver4_empty_id: [],
        }
        mixed_snapshot = GrantSnapshot(
            class_id=CLASS_ID,
            school_id=SCHOOL_ID,
            grants=(
                ActiveGrant(document_id=doc1_id, document_version_id=ver1_id, source_id=str(ver1_id)),
                ActiveGrant(document_id=doc3_id, document_version_id=ver3_id, source_id=str(ver3_id)),
            ),
        )
        reranker.calls = 0
        mixed_metrics: dict = {"path": "unknown"}
        mixed_items = generation._retrieve_records(
            sqlite_db,
            runtime,
            "Năng lượng quang hợp là gì?",
            mixed_snapshot,
            threading.Event(),
            canonical_records=canon_map,
            _metrics=mixed_metrics,
        )
        assert mixed_items
        assert "Quang hợp" in mixed_items[0]["text"]
        assert reranker.calls == 1
        assert mixed_metrics["rerank_status"] == "applied"

        # 2) 1 indexed + 1 empty unindexed still reranks the single indexed corpus directly.
        empty_mix_snapshot = GrantSnapshot(
            class_id=CLASS_ID,
            school_id=SCHOOL_ID,
            grants=(
                ActiveGrant(document_id=doc1_id, document_version_id=ver1_id, source_id=str(ver1_id)),
                ActiveGrant(document_id=doc4_empty_id, document_version_id=ver4_empty_id, source_id=str(ver4_empty_id)),
            ),
        )
        reranker.calls = 0
        generation._retrieve_records(
            sqlite_db,
            runtime,
            "Năng lượng cơ học?",
            empty_mix_snapshot,
            threading.Event(),
            canonical_records=canon_map,
        )
        assert reranker.calls == 1

        # 3) Multi-corpus with global_bm25_rank enabled: 1 query encode, 1 global rerank, preserves _retrieval_arms.
        enc_a.query_encode_calls = 0
        reranker.calls = 0
        multi_snapshot = GrantSnapshot(
            class_id=CLASS_ID,
            school_id=SCHOOL_ID,
            grants=(
                ActiveGrant(document_id=doc1_id, document_version_id=ver1_id, source_id=str(ver1_id)),
                ActiveGrant(document_id=doc2_id, document_version_id=ver2_id, source_id=str(ver2_id)),
            ),
        )
        multi_items = generation._retrieve_records(
            sqlite_db,
            runtime,
            "quang hợp năng lượng",
            multi_snapshot,
            threading.Event(),
        )
        assert multi_items
        assert "quang hợp" in multi_items[0]["text"].casefold()
        assert enc_a.query_encode_calls == 1
        assert reranker.calls == 1
        assert {"dense", "lexical"} <= set(multi_items[0].get("_retrieval_arms") or ())

        # 4) Incompatible encoder profiles never share query vectors in _retrieve_records.
        dir_b = tmp_path / "gen_b"
        build_corpus(
            [TextDocument(str(ver2_id), "Quang hợp ở lá cây xanh.")],
            dir_b,
            encoder=enc_b,
            max_tokens=64,
            source_projection=PROJECTION_VERSION,
        )
        from rag.retrieval.corpus import load_retriever

        ret_a, _, _ = load_retriever(dir1, encoder=enc_a)
        ret_b, _, _ = load_retriever(dir_b, encoder=enc_b)
        assert ret_a.identity["compatibility_profile_id"] != ret_b.identity["compatibility_profile_id"]
        enc_a.query_encode_calls = 0
        enc_b.query_encode_calls = 0
        generation._retrieve_records(
            sqlite_db,
            runtime,
            "Quang hợp là gì?",
            multi_snapshot,
            threading.Event(),
            corpora=lambda: [
                (multi_snapshot.grants[0], ret_a),
                (multi_snapshot.grants[1], ret_b),
            ],
        )
        assert enc_a.query_encode_calls == 1
        assert enc_b.query_encode_calls == 1

        # 5) _is_index_integrity_error distinguishes true index corruption from runtime config mismatches,
        #    evicts the broken retriever, and persists DB rebuild state via mark_retriever_error.
        assert generation._is_index_integrity_error(ValueError("reranker profile changed after index binding")) is False
        assert generation._is_index_integrity_error(ValueError("retrieval configuration/counter changed after index binding")) is False
        assert generation._is_index_integrity_error(ValueError("query encoder canary vector drifted after index binding")) is True
        assert gen1_id in runtime._retrievers

        class _IntegrityFailRet:
            identity: ClassVar = {"profile_id": "px"}
            children: ClassVar = {"c1": {"source_id": str(ver1_id)}}

            def retrieve(self, *_a, **_k):
                raise ValueError("query encoder canary vector drifted after index binding")

        class _NonIntegrityFailRet:
            identity: ClassVar = {"profile_id": "py"}
            children: ClassVar = {"c2": {"source_id": str(ver2_id)}}

            def retrieve(self, *_a, **_k):
                raise ValueError("empty search request")

        generation._retrieve_records(
            sqlite_db,
            runtime,
            "Q?",
            GrantSnapshot(class_id=CLASS_ID, school_id=SCHOOL_ID, grants=(multi_snapshot.grants[0],)),
            threading.Event(),
            corpora=lambda: [(multi_snapshot.grants[0], _IntegrityFailRet())],
        )
        generation._retrieve_records(
            sqlite_db,
            runtime,
            "Q?",
            GrantSnapshot(class_id=CLASS_ID, school_id=SCHOOL_ID, grants=(multi_snapshot.grants[1],)),
            threading.Event(),
            corpora=lambda: [(multi_snapshot.grants[1], _NonIntegrityFailRet())],
        )
        rebuilds = runtime.versions_needing_rebuild()
        assert ver1_id in rebuilds and rebuilds[ver1_id] == (doc1_id, "INDEX_RETRIEVER_ERROR")
        assert ver2_id not in rebuilds
        assert gen1_id not in runtime._retrievers
        with sqlite_db.SessionLocal() as session:
            row1 = session.get(IndexedDocumentVersion, ver1_id)
            row2 = session.get(IndexedDocumentVersion, ver2_id)
            assert row1 is not None
            assert row1.status == IndexStatus.FAILED
            assert row1.corpus_generation_id is None
            assert row1.error_code == "INDEX_RETRIEVER_ERROR"
            assert row2 is not None
            assert row2.status == IndexStatus.READY
    finally:
        asyncio.run(runtime.close())


def test_off_task_and_class_context_forwarding_in_generate_turn(monkeypatch):
    src = str(uuid4())
    grant = ActiveGrant(document_id=uuid4(), document_version_id=uuid4(), source_id=src)
    snapshot = GrantSnapshot(class_id=CLASS_ID, school_id=SCHOOL_ID, grants=(grant,))
    quote = "Este phản ứng với dung dịch NaOH thu được muối và ancol."
    ev = [
        {
            "id": "S1",
            "title": "Hóa 12",
            "text": quote,
            "record": {
                "source_id": src,
                "document_name": "Hóa học 12",
                "section_path": ["Hóa 12"],
                "text": quote,
                "source_spans": [{"source_id": src, "start": 0, "end": len(quote)}],
            },
        }
    ]
    rt = SimpleNamespace(
        settings=Settings(
            ai_turn_deadline_seconds=10.0,
            ai_qa_judge_enabled=False,
            ai_sentence_id_citations=True,
            ai_step_v2_enabled=True,
            ai_soft_landing_enabled=True,
        ),
        tutor_telemetry=TutorTelemetry(),
        pipeline=lambda: object(),
        reranker=lambda: None,
        try_reranker=lambda: None,
        has_reranker_config=lambda: False,
        get_query_vectors=lambda *_a, **_k: {},
        store_query_vectors=lambda *_a, **_k: None,
        canonical_records=lambda _vid, _sha=None: [{"document_name": "Hóa học 12"}],
        retrieval_pool=None,
    )
    session = StepSession(
        plan={
            "version": "qa-step-plan-2.vi1",
            "status": "planned",
            "problem": "Giải phương trình y'' - 5y' + 6y = 0",
            "final_answer": "y = C_1 e^{2x} + C_2 e^{3x}",
            "steps": [{"goal": "Lập pt đặc trưng", "expected": "r^2 - 5r + 6 = 0", "evidence": [], "hints": ["Gợi ý 1"]}],
            "_ai_sources": [src],
            "_ai_recent_turns": [],
        },
        config=TutorConfig().to_dict(),
    )
    captured_quick: list[dict] = []
    monkeypatch.setattr(generation, "_retrieve", lambda *a, **k: ev)
    monkeypatch.setattr(
        generation,
        "check_step_v2",
        lambda *_a, **_k: {"kind": "side_question", "verdict": "off_task", "step": 1, "method": "model", "provenance": []},
    )

    def fake_answer_quick(pipeline, **kwargs):
        captured_quick.append(kwargs)
        return {
            "status": "answered",
            "claims": [{"text": "Xà phòng hóa tạo muối.", "basis": "source", "evidence": [{"source_id": src, "quote": quote, "source_spans": []}]}],
            "missing_parts": [],
            "provenance": [],
        }

    monkeypatch.setattr(generation, "answer_quick", fake_answer_quick)

    # 1) off_task with explicit mode=STEP_BY_STEP preserves unfinished StepSession without injecting step_ctx.
    res_step = generation.generate_turn(
        "Phản ứng xà phòng hóa este tạo ra chất gì?",
        TutorMode.STEP_BY_STEP,
        session,
        snapshot,
        threading.Event(),
        runtime=rt,
        database=None,
        config=TutorConfig(),
        grade=12,
        class_name="Lớp 12A1 — Tổng ôn",
        operation="CHECK",
    )
    assert res_step.step_session is session
    assert "step" in res_step.rendered
    assert "Đang hướng dẫn bài" not in captured_quick[-1]["context_hint"]
    assert captured_quick[-1]["class_name"] == "Lớp 12A1 — Tổng ôn"
    assert captured_quick[-1]["doc_titles"] == ("Hóa học 12",)

    # 2) off_task with explicit mode=QUICK_QA releases StepSession.
    res_quick = generation.generate_turn(
        "Phản ứng xà phòng hóa este tạo ra chất gì?",
        TutorMode.QUICK_QA,
        session,
        snapshot,
        threading.Event(),
        runtime=rt,
        database=None,
        config=TutorConfig(),
        grade=12,
        class_name="Lớp 12A1 — Tổng ôn",
        operation="CHECK",
    )
    assert res_quick.step_session is None
    assert "step" not in res_quick.rendered

    # 3) start_session_v2 receives class_name and doc_titles on exercise turn.
    captured_step: list[dict] = []

    def fake_start_v2(pipeline, **kwargs):
        captured_step.append(kwargs)
        return {"status": "planned", "session": session, "first_hint": {"kind": "hint", "text": "Bắt đầu", "citations": []}, "provenance": []}

    monkeypatch.setattr(generation, "start_session_v2", fake_start_v2)
    generation.generate_turn(
        "Giải phương trình y'' - 5y' + 6y = 0",
        TutorMode.STEP_BY_STEP,
        None,
        snapshot,
        threading.Event(),
        runtime=rt,
        database=None,
        config=TutorConfig(),
        grade=12,
        class_name="Toán 12",
        operation="ASK",
    )
    assert captured_step[0]["class_name"] == "Toán 12"
    assert captured_step[0]["doc_titles"] == ("Hóa học 12",)

    # 4) check_unavailable attaches transient refusal_reason for history filtering.
    unavail = generation._step_result(
        session,
        {"kind": "check_unavailable", "step": 1, "error_code": "deadline_exceeded", "feedback": "Chưa thể kiểm tra câu trả lời lúc này."},
        {src},
        [],
    )
    assert unavail.rendered["refusal_reason"] == "deadline_exceeded"
