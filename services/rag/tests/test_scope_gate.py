"""Unit tests for the non-rule-based Tutor scope router and semantic relevance gate."""

from __future__ import annotations

import sys
from unittest.mock import MagicMock

_AI_ROOT = r"C:\Users\phone\SE2026_T09_preview\services\ai"
if _AI_ROOT not in sys.path:
    sys.path.insert(0, _AI_ROOT)

from app.modules.tutor.scope_gate import filter_relevant_evidence, route_turn_scope


def test_route_turn_scope_switches_to_general_knowledge_on_negation_followup():
    gen = MagicMock()
    gen.generate_text.return_value = (
        '```json\n'
        '{"answer_mode":"general_knowledge","use_course_docs":false,'
        '"excluded_topics":["tích phân","thể tích vật thể"],'
        '"clean_query":"các khái niệm cơ bản của hệ tọa độ Oxyz"}\n```'
    )
    decision = route_turn_scope(
        "Oxyz thuần thôi, k liên quan tích phân.",
        history=[{"role": "assistant", "content": "Trong không gian Oxyz, V = ∫ S(x) dx"}],
        doc_titles=["Giải tích 12 nâng cao"],
        generator=gen,
    )
    assert decision.answer_mode == "general_knowledge"
    assert decision.use_course_docs is False
    assert "tích phân" in decision.excluded_topics
    assert "Oxyz" in decision.clean_query


def test_filter_relevant_evidence_drops_passing_keyword_match():
    gen = MagicMock()
    gen.generate_text.return_value = (
        '```json\n{"keep_indices":[],"reason":"Chỉ nhắc Oxyz trong công thức tích phân thể tích."}\n```'
    )
    evidence = [
        {"text": "Đặt vật thể vào hệ trục Oxyz, thể tích V = ∫_a^b S(x) dx."},
    ]
    kept = filter_relevant_evidence(
        "các khái niệm cơ bản về Oxyz",
        ("tích phân",),
        evidence,
        generator=gen,
    )
    assert kept == []


def test_filter_relevant_evidence_and_router_fail_open_safely():
    gen = MagicMock()
    gen.generate_text.side_effect = RuntimeError("timeout")

    d = route_turn_scope("Khái niệm Oxyz", [], ["Giải tích 12"], generator=gen)
    assert d.use_course_docs is True
    assert d.answer_mode == "hybrid"

    ev = [{"text": "Đoạn A"}]
    assert filter_relevant_evidence("Khái niệm Oxyz", (), ev, generator=gen) == ev
