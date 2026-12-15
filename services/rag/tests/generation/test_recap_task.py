"""Unit tests for qa.recap conversation-recap task and long-chat condense triggers."""
from __future__ import annotations

from rag.generation.contracts.errors import GenerationUnavailable
from rag.generation.pipeline import TaskResult
from rag.generation.runtime.deadline import DeadlineExceeded
from rag.generation.tasks.qa.condense import should_condense
from rag.generation.tasks.qa.recap import (
    EMPTY_SESSION_TEXT,
    RECAP,
    RECAP_LABEL,
    answer_recap,
    deterministic_recap_claims,
)


class _StubPipeline:
    def __init__(self, handler):
        self._handler = handler
        self.calls: list[tuple] = []

    def run(self, spec, task_input, evidence, **kwargs):
        self.calls.append((spec, task_input, evidence, kwargs))
        return self._handler(spec, task_input, evidence, **kwargs)


def test_answer_recap_llm_path_formats_claims_and_label():
    def _handler(spec, task_input, evidence, **_kwargs):
        assert spec is RECAP
        assert evidence == []
        assert task_input["memory_summary"] == "Đã học hàm số và phóng xạ."
        assert task_input["document_names"] == ["Toán lớp 10", "Phương trình vi phân"]
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "claims": [
                    {"text": "**Toán lớp 10**: Định nghĩa hàm số, biến số và ví dụ thể tích."},
                    {"text": "**Phương trình vi phân**: Hiện tượng phóng xạ và phương pháp Euler."},
                ]
            },
            provenance=[{"task": spec.name, "version": spec.version, "outcome": "ok"}],
        )

    pipe = _StubPipeline(_handler)
    out = answer_recap(
        pipe,
        "Từ đầu buổi đến giờ mình đã trao đổi những nội dung nào ở cả hai tài liệu?",
        memory_summary="Đã học hàm số và phóng xạ.",
        memory_key_concepts=["Hàm số", "Phóng xạ"],
        memory_open_topic="Phương pháp Euler",
        recent_turns=[
            {"role": "user", "content": "So sánh Euler hiển và Euler ẩn?"},
            {"role": "assistant", "content": "Euler hiển nhanh nhưng kém ổn định; Euler ẩn ổn định hơn."},
        ],
        document_names=["Toán lớp 10", "Phương trình vi phân"],
    )

    assert out["mode"] == "llm"
    assert len(out["provenance"]) == 1
    rendered = out["rendered"]
    assert rendered["status"] == "answered"
    assert rendered["notice"] is None
    assert rendered["missing_parts"] == []
    assert len(rendered["claims"]) == 2
    for claim in rendered["claims"]:
        assert claim["basis"] == "general"
        assert claim["label"] == RECAP_LABEL
        assert claim["citations"] == []


def test_answer_recap_empty_session_skips_llm():
    pipe = _StubPipeline(lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("should not call LLM")))
    out = answer_recap(
        pipe,
        "Từ đầu buổi đến giờ mình đã học gì?",
        memory_summary="",
        memory_key_concepts=(),
        recent_turns=(),
    )
    assert out["mode"] == "empty"
    assert pipe.calls == []
    assert out["rendered"]["status"] == "answered"
    assert out["rendered"]["claims"][0]["text"] == EMPTY_SESSION_TEXT
    assert out["rendered"]["claims"][0]["label"] == RECAP_LABEL


def test_answer_recap_falls_back_deterministically_on_deadline_or_unavailable():
    for exc in (DeadlineExceeded(), GenerationUnavailable("boom")):
        pipe = _StubPipeline(lambda *_a, _e=exc, **_k: (_ for _ in ()).throw(_e))
        out = answer_recap(
            pipe,
            "Nhắc lại các chủ đề mình đã trao đổi",
            memory_summary="Đã tìm hiểu hàm số, phóng xạ và định luật làm nguội Newton.",
            memory_key_concepts=["Hàm số", "Phóng xạ", "Newton"],
            recent_turns=[
                {"role": "user", "content": "So sánh Euler hiển và Euler ẩn?"},
                {"role": "assistant", "content": "Euler ẩn ổn định hơn Euler hiển."},
            ],
        )
        assert out["mode"] == "deterministic"
        assert out["rendered"]["status"] == "answered"
        joined = "\n".join(c["text"] for c in out["rendered"]["claims"])
        assert "hàm số" in joined.casefold()
        assert "euler" in joined.casefold()


def test_deterministic_recap_claims_deduplicates_topics():
    claims = deterministic_recap_claims(
        memory_summary="Đã trao đổi định nghĩa hàm số và phương trình phóng xạ.",
        memory_key_concepts=["Hàm số", "Phóng xạ"],
        recent_turns=[
            {"role": "user", "content": "So sánh Euler hiển và Euler ẩn?"},
            {"role": "user", "content": "So sánh Euler hiển và Euler ẩn?"},
        ],
    )
    joined = "\n".join(c["text"] for c in claims)
    assert joined.count("So sánh Euler hiển và Euler ẩn?") == 1


def test_should_condense_triggers_on_long_session_recall_queries():
    history = [{"role": "user", "content": "Định nghĩa hàm số là gì?"}]
    assert should_condense(
        "Quay lại ví dụ thể tích hình lập phương lúc đầu buổi, nếu cạnh bằng bốn thì sao?",
        history,
    )
    assert should_condense(
        "So sánh các phương trình mà từ đầu buổi đến giờ chúng ta đã trao đổi ở cả hai tài liệu?",
        history,
    )
    assert should_condense(
        "Nhắc lại mối liên hệ giữa câu hỏi trước với phương trình vi phân cấp một được không?",
        history,
    )
