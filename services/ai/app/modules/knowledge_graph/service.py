"""AI service Knowledge Graph service (CTGDPT 2018 Concept + Exam Strategy Graph)."""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from rag.kg.engine import KgQueryResult, KnowledgeGraphEngine
from rag.kg.sympy_solver import auto_verify_question_math


@lru_cache(maxsize=1)
def get_knowledge_graph() -> KnowledgeGraphEngine:
    """Load and validate the default CTGDPT 2018 Knowledge & Strategy Graph once per process."""
    return KnowledgeGraphEngine.from_seed_dir()


def _normalize_subject(subject_hint: str | None) -> str | None:
    if not subject_hint:
        return None
    low = subject_hint.strip().lower()
    if any(k in low for k in ("toán", "toan", "math", "giải tích", "giai tich", "hình học")):
        return "toan"
    return low


def lookup_background_knowledge(
    question: str,
    *,
    subject_hint: str | None = None,
    grade: int | None = None,
    class_id: str | None = None,
    context_excerpt: str = "",
) -> KgQueryResult:
    """Retrieve scoped prerequisite concepts, exam strategies, and pitfalls in <5ms."""
    engine = get_knowledge_graph()
    subj = _normalize_subject(subject_hint) or "toan"
    effective_grade = grade if isinstance(grade, int) and 1 <= grade <= 12 else 12
    res = engine.query(
        question,
        subject=subj,
        max_grade=effective_grade,
        class_id=class_id,
        context_excerpt=context_excerpt,
    )
    # Fallback to full subject curriculum graph when the class metadata grade
    # is lower than the uploaded textbook / question level (e.g. Grade 12 Calculus
    # uploaded into a sandbox class configured as Grade 6).
    if not res.entry_nodes and effective_grade < 12:
        res = engine.query(
            question,
            subject=subj,
            max_grade=12,
            class_id=class_id,
            context_excerpt=context_excerpt,
        )
    return res


def build_tutor_support_context(
    question: str,
    *,
    subject_hint: str | None = None,
    grade: int | None = None,
    class_id: str | None = None,
    evidence: list[dict[str, Any]] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Build Tier-2 KG prerequisite/strategy context + SymPy verified algebra facts.

    Returns ``(context_text, telemetry)``; fails open to ``("", {})`` on any error
    so it never disrupts the primary grounded RAG tutor flow.
    """
    excerpt_parts = [
        str(item.get("text") or "")[:300]
        for item in (evidence or [])[:2]
        if isinstance(item, dict) and item.get("text")
    ]
    excerpt = "\n".join(excerpt_parts)

    parts: list[str] = []
    telemetry: dict[str, Any] = {}

    try:
        kg_res = lookup_background_knowledge(
            question,
            subject_hint=subject_hint,
            grade=grade,
            class_id=class_id,
            context_excerpt=excerpt,
        )
        telemetry["kg_ms"] = kg_res.elapsed_ms
        telemetry["kg_intent"] = kg_res.intent
        telemetry["kg_prereqs"] = len(kg_res.prerequisites)
        telemetry["kg_methods"] = len(kg_res.methods)
        # Only attach Tier-2 KG block when prerequisites, methods, or pitfalls are relevant.
        if kg_res.prerequisites or kg_res.methods or kg_res.pitfalls:
            kg_text = kg_res.format_context(max_chars=1400)
            if kg_text:
                parts.append(kg_text)
    except Exception:  # noqa: BLE001
        telemetry["kg_error"] = True

    try:
        sym_res = auto_verify_question_math(question, context_excerpt=excerpt)
        telemetry["sympy_ms"] = sym_res.elapsed_ms
        telemetry["sympy_facts"] = len(sym_res.facts)
        if not sym_res.is_empty:
            parts.append(sym_res.format_context())
    except Exception:  # noqa: BLE001
        telemetry["sympy_error"] = True

    return "\n\n".join(parts), telemetry
