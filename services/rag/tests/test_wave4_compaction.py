"""Wave 4 RAG unit tests: structured conversation compaction and deterministic fallback."""
from __future__ import annotations

from types import SimpleNamespace

from rag.generation.pipeline import SchedulerBusy, TaskResult
from rag.generation.registry import catalog
from rag.generation.tasks.qa.compact import (
    COMPACT_MEMORY,
    VERSION,
    compact_memory,
    deterministic_compact_memory,
)


def test_compact_memory_registered_and_validates_schema():
    assert ("qa.compact_memory", VERSION) in {(e["name"], e["version"]) for e in catalog()}
    schema = COMPACT_MEMORY.build_schema({"prior_summary": "", "turns": []}, [])
    assert set(schema["required"]) == {"summary", "key_concepts", "open_topic"}

    validated = COMPACT_MEMORY.validate(
        {
            "summary": "Học sinh đã ôn liên kết ion và đang làm bài tập NaCl.",
            "key_concepts": ["Liên kết ion", "liên kết ion", "NaCl"],
            "open_topic": "Câu b viết công thức electron",
        },
        {},
        [],
    )
    assert validated["key_concepts"] == ["Liên kết ion", "NaCl"]
    assert validated["open_topic"] == "Câu b viết công thức electron"


def test_compact_memory_deterministic_fallback_and_llm_path():
    turns = [
        {"role": "user", "content": f"Câu hỏi {i}: Giải thích khái niệm hóa học số {i}."}
        if i % 2 == 0
        else {"role": "assistant", "content": f"Trả lời {i}: Đây là giải thích chi tiết số {i}."}
        for i in range(20)
    ]
    det = deterministic_compact_memory(turns, max_chars=260)
    assert len(det["summary"]) <= 260
    assert "Câu hỏi 0" in det["summary"]
    assert det["mode"] == "deterministic"

    def busy_run(*_a, **_kw):
        raise SchedulerBusy()

    fallback_res = compact_memory(SimpleNamespace(run=busy_run), turns)
    assert fallback_res["mode"] == "deterministic"
    assert fallback_res["summary"]

    def ok_run(spec, _task_in, _ev, **_kw):
        assert spec.name == "qa.compact_memory"
        return TaskResult(
            spec.name,
            spec.version,
            ok=True,
            value={
                "summary": "Đã học liên kết ion; đang làm câu c.",
                "key_concepts": ["Liên kết ion"],
                "open_topic": "Câu c",
            },
        )

    llm_res = compact_memory(SimpleNamespace(run=ok_run), turns)
    assert llm_res["mode"] == "llm"
    assert llm_res["key_concepts"] == ["Liên kết ion"]


def test_compact_memory_full_rebuild_preserves_head_anchor_over_60_messages():
    turns = [
        {"role": "user", "content": f"Câu hỏi {i}: Chủ đề hóa học số {i}."}
        if i % 2 == 0
        else {"role": "assistant", "content": f"Trả lời {i + 1}: Giải thích số {i}."}
        for i in range(60)
    ]
    res = compact_memory(None, turns, prior_summary="")
    assert res["mode"] == "deterministic"
    assert "Câu hỏi 0" in res["summary"]
    assert "Câu hỏi 58" in res["summary"]
