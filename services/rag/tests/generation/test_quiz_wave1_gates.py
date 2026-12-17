"""Unit tests for Wave 0/1 Quiz quality gates (LaTeX AST, dangling refs, facts, eval)."""

from __future__ import annotations

import math
from types import SimpleNamespace

import pytest
from conftest import FakeGenerator, make_record

from rag.eval.quiz_eval_harness import run_offline_eval
from rag.generation.contracts.errors import ContractError
from rag.generation.grounding.lexical import unsupported_numbers
from rag.generation.grounding.safe_math import (
    MathError,
    evaluate,
    extract_numeric_candidates,
    normalize_latex_numeric,
)
from rag.generation.pipeline import GroundedTaskPipeline
from rag.generation.tasks.quiz.blueprint import parse_quiz_spec
from rag.generation.tasks.quiz.checks import (
    find_external_reference_issues,
    text_external_reference_issue,
)
from rag.generation.tasks.quiz.facts import _lexical as fact_lexical_gate
from rag.generation.tasks.quiz.facts import cache_key as fact_cache_key
from rag.generation.tasks.quiz.items import (
    _check_computation,
    _verify_choice_computation,
)
from rag.generation.tasks.quiz.job import run_job
from rag.generation.tasks.quiz.knowledge_units import build_knowledge_units
from rag.retrieval.canonical_harness import LexicalTokenBudget


@pytest.mark.unit
@pytest.mark.parametrize(
    ("expr", "expected"),
    [
        (r"\frac{1}{2}", 0.5),
        (r"\dfrac{-3}{4}", -0.75),
        (r"\tfrac{2}{5}", 0.4),
        (r"\cfrac{1}{2+3}", 0.2),
        (r"\sqrt{16}", 4.0),
        (r"\sqrt[3]{27}", 3.0),
        (r"2\sqrt{3}", 2.0 * math.sqrt(3.0)),
        (r"2\pi", 2.0 * math.pi),
        (r"15\%", 0.15),
        (r"1{,}5", 1.5),
    ],
)
def test_latex_ast_numeric_normalizer_evaluates_safely(expr: str, expected: float):
    normalized = normalize_latex_numeric(expr)
    got = evaluate(normalized)
    assert got == pytest.approx(expected, rel=1e-9, abs=1e-9)


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_expr",
    [
        "__import__('os').system('echo nope')",
        "lambda: 1",
        "x" * 350,
        r"\frac{1}{",
    ],
)
def test_latex_ast_normalizer_rejects_unsafe_or_malformed_input(bad_expr: str):
    with pytest.raises(MathError):
        evaluate(normalize_latex_numeric(bad_expr))


@pytest.mark.unit
def test_computation_and_lexical_support_handle_latex_fractions_roots_and_percent():
    assert _check_computation(r"\frac{1}{2} + \frac{1}{4}") == pytest.approx(0.75)
    assert _check_computation(r"2\pi * 3", stem="Bán kính r = 3 cm", require_stem_operand=True) == pytest.approx(
        6.0 * math.pi
    )
    assert _check_computation(r"2(3+4)") == pytest.approx(14.0)

    _verify_choice_computation(r"\frac{1}{2} + \frac{1}{2}", [r"$1$"])
    _verify_choice_computation(r"1/4 + 1/2", [r"$\frac{3}{4}$"])
    _verify_choice_computation(r"2 * 10%", [r"$20\%$"])

    with pytest.raises(ContractError, match="computation_not_evaluable"):
        _check_computation(r"\unknown_cmd{1}{2}")

    assert unsupported_numbers(r"Hệ số bằng $\frac{1}{2}$.", "Hệ số là 0,5.") == []
    assert unsupported_numbers(r"Nồng độ $15\%$.", "Nồng độ dung dịch bằng 0,15.") == []
    assert unsupported_numbers(r"Giá trị $\frac{3}{5}$ mol.", "Hòa tan 0,2 mol HCl.")
    cands = extract_numeric_candidates(r"Nghiệm $x_1 = 2$; $x_2 = \frac{1}{2}$")
    assert any(math.isclose(c, 2.0) for c in cands)
    assert any(math.isclose(c, 0.5) for c in cands)


@pytest.mark.unit
def test_strict_dangling_reference_lint_rejects_book_numbers_and_spares_shapes():
    # Textbook numbering rejected even when blocks/figures are attached.
    assert text_external_reference_issue("Dựa vào Hình 5.3, tính diện tích.", has_figure=True, has_table=True) == "missing_visual_reference"
    assert text_external_reference_issue("Theo Bảng 2, xác định khối lượng mol.", has_figure=True, has_table=True) == "missing_document_context"
    assert text_external_reference_issue("Từ Bảng 2.1 suy ra đáp án.", has_table=True) == "missing_document_context"
    assert text_external_reference_issue("Quan sát như hình vẽ để chọn đáp án.", has_figure=False) == "missing_visual_reference"

    # Shape counts, table dimensions, geometric similes, virtual images, and resolved blocks stay allowed.
    for safe_text in (
        "Cho hình 4 cạnh đều có chu vi 20 cm.",
        "Xét hình 3 chiều lập phương cạnh a.",
        "Lập bảng 3 cột mô tả nồng độ.",
        "Hai vec-tơ cộng theo quy tắc như hình bình hành.",
        "Thấu kính phân kì luôn cho ảnh ảo.",
    ):
        assert text_external_reference_issue(safe_text, has_figure=False, has_table=False) is None

    assert text_external_reference_issue("Quan sát bảng sau để tính tổng số mol.", has_table=True) is None
    assert text_external_reference_issue("Quan sát hình sau để xác định cực từ.", has_figure=True) is None
    assert "missing_visual_reference" in find_external_reference_issues(
        {"type": "single_choice", "stem": "Dựa vào Hình 5.3 bên trên.", "correct_answer": "A", "distractors": [], "blocks": []}
    )


@pytest.mark.unit
def test_fact_visual_gate_and_cached_fact_filter_respect_resolved_blocks():
    table_text = "| Chất | Nhiệt độ sôi |\n|---|---|\n| Nước | 100 |\n| Etanol | 78 |"
    rec_bare = make_record(table_text, record_id="bare")
    rec_fig = {
        **make_record("Sơ đồ mạch điện kín gồm nguồn điện và điện trở.", record_id="fig"),
        "figures": [
            {
                "document_id": "11111111-1111-4111-8111-111111111111",
                "document_version_id": "22222222-2222-4222-8222-222222222222",
                "block_id": "p1-f1",
                "page": 1,
                "caption": "Sơ đồ mạch điện",
                "description": "",
            }
        ],
    }

    ev_table = [{"id": "S1", "title": "Bài 1", "text": table_text, "record": rec_bare}]
    table_fact = {
        "id": "f-tab",
        "ku_id": "ku-1",
        "statement": "Bảng sau cho biết nhiệt độ sôi của nước là 100 độ C.",
        "kind": "number",
        "level_hint": "biet",
        "quotes": [{"source_id": "doc-v1", "quote": table_text, "start": 0, "end": len(table_text), "evidence_id": "S1"}],
    }
    assert bool(fact_lexical_gate([table_fact], SimpleNamespace(evidence=ev_table)).value)

    ev_fig = [{"id": "S1", "title": "Bài 1", "text": rec_fig["text"], "record": rec_fig}]
    fig_fact = {
        "id": "f-fig",
        "ku_id": "ku-2",
        "statement": "Hình sau minh họa mạch điện kín gồm nguồn điện và điện trở.",
        "kind": "definition",
        "level_hint": "biet",
        "quotes": [{"source_id": "doc-v1", "quote": rec_fig["text"], "start": 0, "end": len(rec_fig["text"]), "evidence_id": "S1"}],
    }
    assert bool(fact_lexical_gate([fig_fact], SimpleNamespace(evidence=ev_fig)).value)

    numbered_fig_fact = {**fig_fact, "id": "f-num", "statement": "Hình 2.4 minh họa mạch điện kín."}
    assert not fact_lexical_gate([numbered_fig_fact], SimpleNamespace(evidence=ev_fig)).value

    # Cached facts containing "bảng sau" survive job filter ONLY when unit contains an evidence table.
    units = build_knowledge_units([rec_bare], count_tokens=LexicalTokenBudget().count, max_tokens=450)
    unit = units[0]
    key = fact_cache_key(unit, use_sentence_ids=False)
    spec = parse_quiz_spec(
        {
            "class_id": "cls-wave1",
            "purpose": "PRACTICE",
            "grade": 10,
            "subject": "Hóa học",
            "language": "vi",
            "scope": [{"document_version_id": "doc-v1", "section_paths": []}],
            "matrix": [{"section": "Bài 1", "type": "short_essay", "level": "biet", "count": 1}],
        }
    )

    def respond(task, payload, schema, _call):
        if task == "quiz.item.short_essay":
            assert [f["statement"] for f in payload["facts"]] == [table_fact["statement"]]
            quote_enum = schema["properties"]["evidence"]["items"]["oneOf"][0]["properties"]["quote"]["enum"][0]
            return {
                "stem": "Dựa vào bảng sau, hãy nêu nhiệt độ sôi của nước?",
                "rubric": "Nêu được nhiệt độ sôi của nước là 100 độ C.",
                "model_answer": "Nhiệt độ sôi của nước là 100 độ C.",
                "evidence": [{"id": "S1", "quote": quote_enum}],
                "table": "T1",
            }
        raise AssertionError(f"unexpected task {task}")

    res = run_job(
        GroundedTaskPipeline(FakeGenerator(respond)),
        spec,
        units,
        job_id="job-wave1",
        fact_cache={
            key: [
                {**table_fact, "ku_id": unit.id},
                {**numbered_fig_fact, "ku_id": unit.id},
            ]
        },
        verify="basic",
    )
    assert len(res["drafts"]) == 1
    assert res["drafts"][0]["item"]["blocks"][0]["kind"] == "table"


@pytest.mark.unit
def test_eval_harness_offline_baseline_passes_all_gates():
    report = run_offline_eval()
    assert report["all_gates_passed"] is True
    assert report["overall_gate_pass_rate"] == 1.0
