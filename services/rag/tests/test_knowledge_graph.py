"""Tests for CTGDPT 2018 Knowledge & Strategy Graph schema, DAG invariants, and retrieval."""

from __future__ import annotations

import pytest

from rag.kg import (
    KgEdge,
    KgNode,
    KnowledgeGraphEngine,
    auto_verify_question_math,
    run_symbolic_op,
    validate_graph,
)


def test_default_math_gdpt2018_seed_is_valid_dag_and_balanced_latex() -> None:
    engine = KnowledgeGraphEngine.from_seed_dir()
    assert len(engine.nodes) >= 30
    assert len(engine.edges) >= 40
    assert validate_graph(list(engine.nodes.values()), engine.edges) == []
    # CTGDPT 2018 sanity: no Số phức; includes Bayes & grouped statistics.
    assert "math12.prob.conditional_bayes" in engine.nodes
    assert "math12.stat.grouped_variance" in engine.nodes
    assert all("số phức" not in n.title.lower() for n in engine.nodes.values())


def test_validator_rejects_requires_cycle_and_unbalanced_latex() -> None:
    n1 = KgNode(id="a", subject="toan", grade=11, node_type="concept", title="A", summary_card="$x^2")
    n2 = KgNode(id="b", subject="toan", grade=12, node_type="concept", title="B", summary_card="ok")
    edges = [
        KgEdge(src_id="a", dst_id="b", relation="REQUIRES"),
        KgEdge(src_id="b", dst_id="a", relation="REQUIRES"),
    ]
    errors = validate_graph([n1, n2], edges)
    assert any("unbalanced $" in e for e in errors)
    assert any("REQUIRES cycle" in e for e in errors)


def test_prerequisite_gap_grade12_student_asks_why_derivative_sqrt() -> None:
    engine = KnowledgeGraphEngine.from_seed_dir()
    res = engine.query(
        "Tại sao ở ví dụ 1 chứng minh hàm số nghịch biến lại có công thức đạo hàm f'(x) = -x/sqrt(1-x^2)?",
        subject="toan",
        max_grade=12,
        context_excerpt="Ví dụ 1. Chứng minh hàm số f(x) = sqrt(1 - x^2) nghịch biến trên đoạn [0; 1].",
    )
    assert not res.is_empty
    assert res.elapsed_ms < 20.0
    all_ids = {n.id for n in (*res.entry_nodes, *res.prerequisites)}
    assert "math11.deriv.chain_rule" in all_ids
    ctx = res.format_context()
    assert "CTGDPT 2018" in ctx
    assert "đạo hàm hàm hợp" in ctx.lower()


def test_exam_strategy_surfaces_fast_method_and_pitfall() -> None:
    engine = KnowledgeGraphEngine.from_seed_dir()
    res = engine.query(
        "Cách giải nhanh tìm số giá trị nguyên của m để hàm số y = |f(x^2 - 2x) + m| có đúng 5 điểm cực trị?",
        subject="toan",
        max_grade=12,
    )
    method_ids = [m.id for m in res.methods]
    pitfall_ids = [p.id for p in res.pitfalls]
    assert "method.ghep_truc" in method_ids
    assert "pitfall.nghiem_boi_chan" in pitfall_ids
    assert res.elapsed_ms < 20.0


def test_bayes_tree_strategy_and_pitfall_for_2025_exam() -> None:
    engine = KnowledgeGraphEngine.from_seed_dir()
    res = engine.query(
        "Bài toán thực tế xét nghiệm y tế hỏi xác suất có điều kiện Bayes làm sao giải nhanh?",
        subject="toan",
        max_grade=12,
    )
    assert any(m.id == "method.so_do_cay_bayes" for m in res.methods)
    assert any(p.id == "pitfall.nham_chieu_bayes" for p in res.pitfalls)


def test_grade_and_class_isolation_enforced() -> None:
    engine = KnowledgeGraphEngine.from_seed_dir()
    res10 = engine.query("cực trị và tích phân", subject="toan", max_grade=10)
    for node in (*res10.entry_nodes, *res10.prerequisites, *res10.methods, *res10.pitfalls):
        assert node.grade <= 10

    # Class-scoped custom method must never leak to another class.
    nodes = list(engine.nodes.values()) + [
        KgNode(
            id="method.custom_class_a",
            subject="toan",
            grade=12,
            node_type="method",
            scope="class",
            class_id="class-A",
            title="Mẹo riêng lớp A về ghép trục",
            summary_card="Kỹ thuật riêng của thầy lớp A.",
            keywords=("ghép trục", "mẹo lớp A"),
            valid_when="Chỉ dùng cho lớp A.",
            exam_cost="fast",
        )
    ]
    scoped_engine = KnowledgeGraphEngine(nodes, engine.edges)
    res_a = scoped_engine.query("mẹo lớp A ghép trục", subject="toan", max_grade=12, class_id="class-A")
    res_b = scoped_engine.query("mẹo lớp A ghép trục", subject="toan", max_grade=12, class_id="class-B")
    assert any(m.id == "method.custom_class_a" for m in res_a.methods)
    assert all(m.id != "method.custom_class_a" for m in res_b.methods)


def test_sympy_auto_verify_derivative_and_asymptotes() -> None:
    # 1. Derivative of sqrt(1 - x^2)
    res_d = auto_verify_question_math("Tại sao đạo hàm của f(x) = sqrt(1 - x^2) lại ra -x/sqrt(1-x^2)?")
    assert not res_d.is_empty
    ctx_d = res_d.format_context()
    assert "SYMPY" in ctx_d
    assert "\\frac{- x}{\\sqrt{1 - x^{2}}}" in ctx_d or "- \\frac{x}{\\sqrt{1 - x^{2}}}" in ctx_d

    # 2. Asymptotes of y = (2x - 1)/(x + 2)
    res_a = auto_verify_question_math(r"Tìm tiệm cận ngang và tiệm cận đứng của đồ thị hàm số $y = \frac{2x - 1}{x + 2}$")
    ctx_a = res_a.format_context()
    assert "y = 2" in ctx_a
    assert "x = -2" in ctx_a


def test_sympy_extrema_rejects_even_multiplicity_no_sign_change() -> None:
    # f(x) = x^3 has f'(0) = 0 (even multiplicity) -> NOT an extremum!
    out = run_symbolic_op({"op": "extrema", "expr": "x^3"})
    assert out["extrema"] == []
    assert "0" in out["rejected_no_sign_change"]

    # f(x) = x^3 - 3*x has local max at x=-1, local min at x=1
    out2 = run_symbolic_op({"op": "extrema", "expr": "x^3 - 3*x"})
    kinds = {e["x"]: e["kind"] for e in out2["extrema"]}
    assert kinds == {"-1": "cực đại", "1": "cực tiểu"}


def test_sympy_count_integers_and_sandbox_security() -> None:
    cnt = run_symbolic_op({"op": "count_integers", "var": "m", "expr": "m^2 - 4", "cmp": "<=", "rhs": "0", "low": -10, "high": 10})
    assert cnt["count"] == 5  # -2, -1, 0, 1, 2

    with pytest.raises(ValueError, match="Forbidden"):
        run_symbolic_op({"op": "simplify", "expr": "__import__('os').system('echo pwn')"})
