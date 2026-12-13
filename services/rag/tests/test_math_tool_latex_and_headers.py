"""Unit tests for:
1. Safe AST multi-step math calculator (`math_tool.py`) & `RagPipeline(enable_math_tool=True)`
2. KaTeX-compatible LaTeX delimiter normalization & balance checks (`rag_answer.py`)
3. Repeating header/footer/watermark stripping in `canonical_to_rag_chunks` (`rag_bridge.py`)
"""
from __future__ import annotations

import json

import pytest

from services.rag.generation.math_tool import (
    evaluate_expression,
    evaluate_steps,
    needs_math_tool,
)
from services.rag.generation.rag_answer import (
    has_balanced_latex,
    normalize_latex_delimiters,
    validate_answer,
)
from services.rag.idp.rag_bridge import canonical_to_rag_chunks
from services.rag.pipeline import RagPipeline
from services.rag.retrieval.global_summary import build_global_section_context
from services.rag.search.retrieval_plan import SearchRequest


def test_safe_ast_math_tool_multistep_and_security_guards():
    assert needs_math_tool("Tính nồng độ mol của 11,7g NaCl trong 0,5 lít dung dịch") is True
    assert needs_math_tool("Định luật II Newton là gì?") is False

    # Multi-step quadratic & chemistry calculation
    quad = evaluate_steps([
        {"name": "delta", "expr": "(-7)**2 - 4*1*12"},
        {"name": "x1", "expr": "(7 + sqrt(delta)) / 2"},
        {"name": "x2", "expr": "(7 - sqrt(delta)) / 2"},
    ])
    assert quad["results"] == {"delta": 1, "x1": 4, "x2": 3}

    chem = evaluate_steps([
        {"name": "n", "expr": "11.7 / 58.5"},
        {"name": "cm", "expr": "n / 0.5"},
    ])
    assert chem["results"] == {"n": 0.2, "cm": 0.4}

    assert evaluate_expression("solve_quadratic(1, -5, 6)") == {"delta": 1.0, "roots": [3.0, 2.0]}
    assert evaluate_expression("pct_change(33.0, 37.5)") == pytest.approx(13.636364)

    # Security & DoS guards: never allow code injection, attributes, or huge powers.
    for dangerous in (
        "__import__('os').system('echo pwn')",
        "(1).__class__.__bases__",
        "9 ** 9999",
        "1 / 0",
        "factorial(500)",
    ):
        with pytest.raises(ValueError):
            evaluate_expression(dangerous)


def test_latex_delimiter_normalization_and_balance_check():
    raw = r"Công thức nghiệm là \(x_1 = \frac{-b + \sqrt{\Delta}}{2a}\) và \[\Delta = b^2 - 4ac\]"
    norm = normalize_latex_delimiters(raw)
    assert norm == r"Công thức nghiệm là $x_1 = \frac{-b + \sqrt{\Delta}}{2a}$ và $$\Delta = b^2 - 4ac$$"
    assert has_balanced_latex(norm) is True
    assert has_balanced_latex(r"Lỗi mở $F = ma chưa đóng") is False

    ev = [{
        "id": "S1",
        "text": "F = m * a",
        "record": {"source_id": "s1", "source_spans": [{"source_start": 0, "source_end": 9}]},
    }]
    payload = {
        "status": "answered",
        "correction_note": "",
        "claims": [{"text": r"Theo tài liệu, công thức là \(F = m \cdot a\).", "evidence": [{"id": "S1"}]}],
        "general_knowledge_note": "",
        "clarification_question": "",
        "media_refs": [],
    }
    validated = validate_answer({"finish_reason": "stop", "text": json.dumps(payload)}, ev, policy="edu_tutor")
    assert "$F = m \\cdot a$" in validated["claims"][0]["text"]


def test_canonical_to_rag_chunks_strips_repeating_headers_and_footers():
    canonical = {
        "source_path": "de_hoa_10.pdf",
        "pages": [
            {
                "page_number": p,
                "blocks": [
                    {"block_id": f"h{p}", "type": "Text", "text": f"TẶNG 100% HỌC PHÍ - HOTLINE 1900.9097\nTRANG: {p}"},
                    {"block_id": f"b{p}", "type": "Text", "text": f"Nội dung bài học duy nhất ở trang {p}."},
                ],
            }
            for p in range(1, 5)
        ],
    }
    chunks = canonical_to_rag_chunks(canonical, source_id="src-hoa", strip_repeating_headers=True)
    joined = "\n".join(ch["text"] for ch in chunks)
    assert "TẶNG 100% HỌC PHÍ" not in joined
    assert "TRANG: 1" not in joined
    assert "Nội dung bài học duy nhất ở trang 1." in joined
    assert "Nội dung bài học duy nhất ở trang 4." in joined


def test_pipeline_enable_math_tool_injects_verified_calculations():
    class _Counter:
        identity = {"version": "t-cnt", "unit": "chars"}
        def count(self, t): return len(t)
        def count_messages(self, ms): return sum(len(m["content"]) for m in ms)

    class _SeqGen:
        def __init__(self):
            self.counter = _Counter()
            self.identity = {"version": "seq-gen-1"}
            self.context_tokens = 8192
            self.max_new_tokens = 256
            self.calls = []

        def count_messages(self, ms):
            return self.counter.count_messages(ms)

        def generate(self, messages, schema):
            self.calls.append(messages)
            if len(self.calls) == 1:
                return {"finish_reason": "stop", "text": json.dumps({
                    "needs_calculation": True,
                    "steps": [{"name": "a", "expr": "25 / 5"}],
                })}
            return {"finish_reason": "stop", "text": json.dumps({
                "status": "answered",
                "correction_note": "",
                "claims": [{"text": r"Gia tốc là $a = \frac{F}{m} = \frac{25}{5} = 5\text{ m/s}^2$.", "evidence": [{"id": "S1"}]}],
                "general_knowledge_note": "",
                "clarification_question": "",
                "media_refs": [],
            })}

    children = {
        "c1": {
            "id": "c1", "source_id": "phys", "section_id": "s1",
            "section_path": ["Vật lí 10", "Định luật II Newton"],
            "text": "Định luật II Newton: a = F / m.",
            "source_spans": [{"start": 0, "end": 31, "source_start": 0, "source_end": 31}],
        }
    }

    class _Ret:
        def __init__(self):
            self.children = children
            self.counter = _Counter()
            self.identity = {"version": "t-ret"}
        def retrieve(self, req, *, authorize, **_kw):
            ctx = build_global_section_context(children, ["c1"], authorize(), query=req.query, counter=self.counter, max_tokens=4096)
            return {"context": ctx, "results": [], "trace": {"mode": ctx["mode"]}}

    gen = _SeqGen()
    pipe = RagPipeline(_Ret(), generator=gen, answer_policy="edu_tutor", enable_math_tool=True)
    res = pipe.answer(SearchRequest(query="Tính gia tốc a khi lực F = 25 N và khối lượng m = 5 kg"), authorize=lambda: {"c1"})
    assert res["status"] == "answered"
    assert res["trace"]["math_tool"]["status"] == "computed"
    assert res["trace"]["math_tool"]["results"] == {"a": 5}
    assert "Kết quả tính toán đã kiểm chứng bằng máy tính" in gen.calls[1][-1]["content"]
