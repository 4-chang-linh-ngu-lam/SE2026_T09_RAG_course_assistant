"""Unit tests for Visual Chat engine (SymPy Bảng Biến Thiên, CSP sandbox, and safety validator)."""
from __future__ import annotations

from rag.visual import (
    build_sandbox_html,
    generate_visual_widget,
    render_variation_table_html,
    validate_visual_code_safety,
)


def test_variation_table_cubic_and_rational_sympy_verified() -> None:
    cubic = render_variation_table_html("x^3 - 3*x + 2")
    assert cubic is not None
    assert cubic.kind == "variation_table"
    assert "-1" in cubic.html and "1" in cubic.html
    assert "↗" in cubic.html and "↘" in cubic.html
    assert "Content-Security-Policy" in cubic.html

    rational = render_variation_table_html("(2*x - 1)/(x + 2)")
    assert rational is not None
    assert "‖" in rational.html
    assert "-2" in rational.html


def test_visual_code_safety_validator_blocks_unsafe_apis() -> None:
    assert validate_visual_code_safety("const board = JXG.JSXGraph.initBoard('jxgbox', {axis:true});") == []
    assert "network_fetch" in validate_visual_code_safety("fetch('https://evil.com')")
    assert "parent_access" in validate_visual_code_safety("window.parent.postMessage('x', '*')")
    assert "storage_cookie" in validate_visual_code_safety("console.log(document.cookie)")
    assert "dynamic_eval" in validate_visual_code_safety("eval('alert(1)')")


def test_generate_visual_widget_routes_bbt_deterministically_without_llm() -> None:
    widget = generate_visual_widget(
        question="Lập bảng biến thiên của hàm số y = x^3 - 3x + 2",
        visual_brief="Vẽ bảng biến thiên của y = x^3 - 3x + 2",
        generator=None,
    )
    assert widget is not None
    assert widget.kind == "variation_table"
    assert "3x^2 - 3" in widget.html or "3x^2-3" in widget.html.replace(" ", "")


def test_build_sandbox_html_includes_csp_and_jsxgraph() -> None:
    doc = build_sandbox_html("Đồ thị", '<div id="jxgbox"></div>', "var x = 1;", include_jsxgraph=True)
    assert "Content-Security-Policy" in doc
    assert "jsxgraphcore.js" in doc
    assert "connect-src 'none'" in doc
