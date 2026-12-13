"""Wave 1 AI Tutor tests: shorthand default, global summary path, and pinned problem across long turns."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from threading import Event
from types import SimpleNamespace
from typing import ClassVar
from uuid import UUID, uuid4

from rag.citations.source_quotes import sentence_unit_enums
from rag.generation.pipeline import TaskResult
from rag.generation.policy.config import TutorConfig
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.retrieval.corpus import load_retriever

from app.config import Settings
from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.tutor import generation
from app.modules.tutor.models import (
    Conversation,
    Message,
    MessageRole,
    MessageStatus,
    TutorMode,
)
from app.modules.tutor.service import find_pinned_problem
from app.runtime.rag_runtime import RagRuntime

SCHOOL_ID = UUID("00000000-0000-0000-0000-0000000005c0")
CLASS_ID = UUID("00000000-0000-0000-0000-00000000c1a5")


class _StubCounter:
    identity: ClassVar[dict] = {"kind": "test_words", "unit": "tokens", "version": 1}

    def count(self, text: str) -> int:
        return max(1, len(text.split()))


class _StubEncoder:
    counter = _StubCounter()
    identity: ClassVar[dict] = {
        "adapter": "test-stub-bge",
        "model_sha256": "a" * 64,
        "dimension": 8,
        "passage_prefix": "",
    }

    def encode(self, texts, **_kwargs):
        import numpy as np

        vecs = np.ones((len(texts), 8), dtype=np.float32)
        vecs /= np.linalg.norm(vecs, axis=1, keepdims=True)
        return vecs, {"items": len(texts)}


def test_settings_shorthand_probe_enabled_by_default():
    assert Settings(ai_environment="local_dev").ai_shorthand_probe_enabled is True


def test_pinned_problem_survives_beyond_six_turn_window_and_ignores_revoked_assistant(
    sqlite_db, tmp_path, monkeypatch
):
    user_id = uuid4()
    conv_id = uuid4()
    t0 = datetime(2026, 12, 14, 1, 0, tzinfo=UTC)

    with sqlite_db.SessionLocal.begin() as session:
        session.add(
            Conversation(
                id=conv_id,
                user_id=user_id,
                class_id=CLASS_ID,
                school_id=SCHOOL_ID,
                title="Bài tập đa phần",
                default_mode=TutorMode.QUICK_QA,
            )
        )
        # Turn 1: Student pastes multi-part exercise.
        problem_text = "Cho tam giác ABC vuông tại A, AB = 6cm, AC = 8cm. a) Tính BC b) Tính AH c) Chứng minh..."
        session.add(
            Message(
                conversation_id=conv_id,
                role=MessageRole.USER,
                mode=TutorMode.QUICK_QA,
                status=MessageStatus.COMPLETED,
                content=problem_text,
                created_at=t0,
            )
        )
        # Revoked assistant turn containing confidential material (must NEVER enter find_pinned_problem).
        session.add(
            Message(
                conversation_id=conv_id,
                role=MessageRole.ASSISTANT,
                mode=TutorMode.QUICK_QA,
                status=MessageStatus.COMPLETED,
                content="Câu trả lời cũ từ tài liệu bị thu hồi: SECRET_CANARY_REVOKED",
                created_at=t0 + timedelta(seconds=10),
            )
        )
        # Turns 2..8: 7 follow-up turns pushing Turn 1 outside 6-turn window.
        for i in range(1, 8):
            session.add(
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.USER,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    content=f"Em cảm ơn thầy ở bước {i}",
                    created_at=t0 + timedelta(minutes=i),
                )
            )
            session.add(
                Message(
                    conversation_id=conv_id,
                    role=MessageRole.ASSISTANT,
                    mode=TutorMode.QUICK_QA,
                    status=MessageStatus.COMPLETED,
                    content=f"Hướng dẫn bước {i}",
                    created_at=t0 + timedelta(minutes=i, seconds=5),
                )
            )

    with sqlite_db.SessionLocal() as session:
        pinned = find_pinned_problem(session, conv_id)
    assert pinned is not None
    assert "Cho tam giác ABC vuông tại A" in pinned["text"]
    assert "SECRET_CANARY_REVOKED" not in pinned["text"]

    # Wire pinned_problem into generate_turn for "câu c làm sao?" vs unrelated question.
    doc_id, ver_id = uuid4(), uuid4()
    scope = GrantSnapshot(
        school_id=SCHOOL_ID,
        class_id=CLASS_ID,
        grants=(
            ActiveGrant(
                document_id=doc_id,
                document_version_id=ver_id,
                source_id=str(ver_id),
                title="Hình học 9",
                access_scope="CLASS_GRANT",
            ),
        ),
    )
    settings = Settings(ai_environment="local_dev", ai_index_root=tmp_path)
    runtime = RagRuntime(settings)
    runtime._encoder = _StubEncoder()

    seen_calls: list[tuple[str, dict]] = []

    def fake_run(spec, task, evidence, **_kwargs):
        seen_calls.append((spec.name, task))
        if spec.name == "qa.condense":
            return TaskResult(
                spec.name,
                spec.version,
                ok=True,
                value={
                    "standalone_question": "Câu c bài tam giác ABC vuông tại A làm sao?",
                    "intent": "DOC_QUESTION",
                    "needs_retrieval": False,
                },
            )
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "status": "answered",
                "claims": [{"text": "Xét hai tam giác đồng dạng.", "basis": "general", "evidence": []}],
                "missing_parts": [],
            },
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_run))
    recent_history = [
        {"role": "user", "content": "Em cảm ơn thầy ở bước 6"},
        {"role": "assistant", "content": "Hướng dẫn bước 6"},
        {"role": "user", "content": "Em cảm ơn thầy ở bước 7"},
        {"role": "assistant", "content": "Hướng dẫn bước 7"},
    ]
    cfg = TutorConfig(allow_general_knowledge=True)

    seen_calls.clear()
    generation.generate_turn(
        "câu c làm sao?",
        TutorMode.QUICK_QA,
        None,
        scope,
        Event(),
        recent_history,
        runtime=runtime,
        database=sqlite_db,
        config=cfg,
        grade=9,
        operation="ASK",
        class_name="Toán 9A",
        pinned_problem=pinned,
    )
    condense_tasks = [task for name, task in seen_calls if name == "qa.condense"]
    assert len(condense_tasks) == 1
    assert any("Cho tam giác ABC vuông tại A" in t["content"] for t in condense_tasks[0]["history"])
    quick_tasks = [task for name, task in seen_calls if name == "qa.quick"]
    assert "Cho tam giác ABC vuông tại A" in quick_tasks[0]["context_hint"]

    # Unrelated question must NOT attach the pinned math problem.
    seen_calls.clear()
    generation.generate_turn(
        "Liên kết ion là gì?",
        TutorMode.QUICK_QA,
        None,
        scope,
        Event(),
        recent_history,
        runtime=runtime,
        database=sqlite_db,
        config=cfg,
        grade=10,
        operation="ASK",
        class_name="Hóa học 10",
        pinned_problem=pinned,
    )
    quick_unrelated = [task for name, task in seen_calls if name == "qa.quick"]
    assert "Cho tam giác ABC" not in quick_unrelated[0]["context_hint"]


def test_generate_turn_uses_global_summary_with_zero_extra_llm_calls(
    sqlite_db, tmp_path, monkeypatch
):
    doc_id, ver_id = uuid4(), uuid4()
    enc = _StubEncoder()
    corpus_dir = tmp_path / "corpora" / str(ver_id) / "gen1"
    doc_text = (
        "# Chương 3. Liên kết hóa học\n\n"
        "Hoạt động khởi động: Quan sát mô hình nguyên tử.\n\n"
        "Ghi nhớ: Liên kết ion là lực hút tĩnh điện giữa ion dương và ion âm."
    )
    build_corpus([TextDocument(str(ver_id), doc_text)], corpus_dir, encoder=enc, max_tokens=64)
    ret, _, _ = load_retriever(corpus_dir, encoder=enc)

    scope = GrantSnapshot(
        school_id=SCHOOL_ID,
        class_id=CLASS_ID,
        grants=(
            ActiveGrant(
                document_id=doc_id,
                document_version_id=ver_id,
                source_id=str(ver_id),
                title="Hóa học 10",
                access_scope="CLASS_GRANT",
            ),
        ),
    )
    settings = Settings(ai_environment="local_dev", ai_index_root=tmp_path)
    runtime = RagRuntime(settings)
    runtime._encoder = enc

    calls: list[str] = []

    def fake_run(spec, _task, evidence, **_kwargs):
        calls.append(spec.name)
        assert evidence, "global summary must populate grounded evidence"
        enums = sentence_unit_enums(evidence)
        assert enums.get("S1"), "global summary evidence must yield valid sentence units"
        schema = spec.build_schema(_task, evidence)
        assert "S1.1" in str(schema)
        quote = evidence[0]["text"]
        assert "Ghi nhớ: Liên kết ion" in quote
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "status": "answered",
                "claims": [
                    {
                        "text": "Liên kết ion được tạo bởi lực hút tĩnh điện.",
                        "basis": "source",
                        "evidence": [
                            {
                                "source_id": evidence[0]["record"]["source_id"],
                                "quote": quote,
                                "source_spans": evidence[0]["record"]["source_spans"],
                            }
                        ],
                    }
                ],
                "missing_parts": [],
            },
        )

    monkeypatch.setattr(runtime, "pipeline", lambda: SimpleNamespace(run=fake_run))
    metrics: dict = {"mode": "quick_qa", "path": "unknown"}
    res = generation._generate_turn(
        "Tóm tắt kiến thức trọng tâm trong tài liệu lớp",
        TutorMode.QUICK_QA,
        None,
        scope,
        Event(),
        [],
        runtime=runtime,
        database=sqlite_db,
        config=TutorConfig(),
        grade=10,
        operation="ASK",
        class_name="Hóa học 10",
        corpora_list=[(scope.grants[0], ret)],
        deadline=1e18,
        _metrics=metrics,
    )
    assert calls == ["qa.quick"]  # Zero extra LLM calls for planning/expansion
    assert metrics["path"] == "global_summary"
    assert res.rendered["status"] == "answered"
    assert res.rendered["claims"][0]["citations"][0]["source_id"] == str(ver_id)
