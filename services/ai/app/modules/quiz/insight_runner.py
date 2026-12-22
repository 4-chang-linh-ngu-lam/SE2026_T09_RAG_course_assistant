"""Adapter connecting the insight-driven quiz pipeline and exam PDF renderer to the AI service."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

from rag.generation.tasks.quiz.architect import ExamSlotPlan, plan_exam_architecture
from rag.generation.tasks.quiz.insight_gen import (
    GeneratedCandidate,
    generate_insight_item,
    normalize_curriculum_style,
    propose_deep_ideas,
    repair_from_audit,
)
from rag.generation.tasks.quiz.quality_gate import evaluate_candidate
from rag.visual.exam_pdf import ExamRenderItem, build_exam_html, select_auto_svg


def _as_statement_tuples(raw: list[Any] | tuple[Any, ...] | None) -> tuple[tuple[str, str], ...]:
    out: list[tuple[str, str]] = []
    for idx, entry in enumerate(raw or ()):
        if isinstance(entry, dict):
            label = str(entry.get("label") or chr(ord("a") + idx))
            text = str(entry.get("text") or "")
            out.append((label, text))
        elif isinstance(entry, (tuple, list)) and len(entry) >= 2:
            out.append((str(entry[0]), str(entry[1])))
    return tuple(out)


def _candidate_to_draft(
    slot: ExamSlotPlan,
    cand: GeneratedCandidate,
    *,
    passed: bool,
    reasons: list[str],
    row_index: int,
) -> dict[str, Any]:
    """Convert a verified ``GeneratedCandidate`` into the draft dict shape persisted by ``service.py``."""
    render_item = ExamRenderItem(
        number=row_index + 1,
        stem=cand.stem,
        item_type=slot.item_type,
        answer=cand.answer,
        core_insight=cand.core_insight or "",
        visual_intent=cand.visual_intent or "",
        statements=_as_statement_tuples(cand.statements),
        solution=tuple(cand.compact_solution or ()),
    )
    svg = select_auto_svg(render_item)
    item: dict[str, Any] = {
        "type": slot.item_type,
        "stem": cand.stem,
        "answer": cand.answer,
        "solution": list(cand.compact_solution or ()),
        "core_insight": cand.core_insight,
        "level": slot.level,
        "topic": slot.primary_topic,
    }
    if cand.statements:
        item["statements"] = list(cand.statements)
    if svg:
        item["svg"] = svg

    return {
        "slot_id": slot.slot_id,
        "row_index": row_index,
        "section_key": slot.section_key,
        "status": "PASSED" if passed else "REVIEW_REQUIRED",
        "item": item,
        "checks": {
            "sandbox_ok": bool(cand.sandbox_ok),
            "quality_gate_passed": bool(passed),
            "reasons": list(reasons),
        },
        "source_refs": [],
        "slot_meta": {
            "source": "theory",
            "role": slot.role,
            "section_key": slot.section_key,
            "row_index": row_index,
            "answer_format": slot.answer_format,
            "pipeline": "insight_v1",
        },
    }


def _generate_one_slot(
    slot: ExamSlotPlan,
    generator: Any,
    *,
    max_attempts: int = 2,
    run_difficulty_probe: bool = True,
) -> tuple[GeneratedCandidate | None, bool, list[str]]:
    best: tuple[GeneratedCandidate, bool, list[str]] | None = None
    for _ in range(max(1, max_attempts)):
        ideas = propose_deep_ideas(slot, generator=generator, count=3)
        selected = ideas[0] if ideas else None
        cand = generate_insight_item(slot, generator=generator, selected_idea=selected)
        if cand is None or not cand.sandbox_ok:
            continue

        p_stem, p_insight, p_sol = normalize_curriculum_style(
            cand.stem,
            cand.core_insight,
            cand.compact_solution,
            cand.answer,
            generator=generator,
            sandbox_stdout=cand.sandbox_stdout or "",
        )
        polished = replace(
            cand,
            stem=p_stem,
            core_insight=p_insight,
            compact_solution=p_sol,
        )
        gate = evaluate_candidate(
            slot,
            polished,
            generator=generator,
            run_difficulty_probe=run_difficulty_probe,
        )
        if not gate.passed and gate.fidelity_ok and gate.reasons:
            repaired = repair_from_audit(
                polished,
                gate.reasons,
                generator=generator,
                sandbox_stdout=cand.sandbox_stdout or "",
            )
            if repaired is not None:
                polished = repaired
                gate = evaluate_candidate(
                    slot,
                    polished,
                    generator=generator,
                    run_difficulty_probe=run_difficulty_probe,
                )

        if gate.passed:
            return polished, True, []
        if best is None:
            best = (polished, False, list(gate.reasons or ()))
    if best is None:
        return None, False, ["generation_failed"]
    return best


def run_insight_exam_job(
    generator: Any,
    *,
    job_id: str,
    preset_id: str = "thpt_2025_toan",
    topics: list[str] | None = None,
    max_attempts: int = 2,
    run_difficulty_probe: bool = True,
    cancelled: Any = None,
    progress: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """Run the insight-driven exam pipeline and return a ``run_job``-compatible result dict."""
    slots = plan_exam_architecture(preset_id=preset_id, topics=topics)
    drafts: list[dict[str, Any]] = []
    status_counts: dict[str, int] = {"PASSED": 0, "REVIEW_REQUIRED": 0, "FAILED": 0}

    total = len(slots)
    for idx, slot in enumerate(slots):
        if cancelled is not None and cancelled.is_set():
            break
        cand, passed, reasons = _generate_one_slot(
            slot,
            generator,
            max_attempts=max_attempts,
            run_difficulty_probe=run_difficulty_probe,
        )
        if cand is None:
            status_counts["FAILED"] += 1
        else:
            draft = _candidate_to_draft(
                slot,
                cand,
                passed=passed,
                reasons=reasons,
                row_index=idx,
            )
            drafts.append(draft)
            status_counts[draft["status"]] = status_counts.get(draft["status"], 0) + 1
        if progress is not None:
            progress(idx + 1, total)

    return {
        "version": "insight_v1",
        "job_id": job_id,
        "drafts": drafts,
        "layouts": [],
        "shortages": [],
        "fact_errors": [],
        "status_counts": status_counts,
        "key_positions": {},
        "exam_critic": {},
        "fact_extraction": {"cached_units": 0, "extracted_units": 0, "rounds": 0},
        "units": [],
    }


def render_exam_html_from_drafts(
    drafts: list[dict[str, Any]],
    *,
    title: str = "KỲ THI THỬ TỐT NGHIỆP THPT",
    subtitle: str = "Môn thi: TOÁN",
    include_solutions: bool = True,
) -> str:
    """Render persisted quiz drafts into standalone exam HTML via ``rag.visual.exam_pdf``."""
    p1: list[ExamRenderItem] = []
    p2: list[ExamRenderItem] = []
    p3: list[ExamRenderItem] = []
    for draft in drafts:
        item = draft.get("item") if isinstance(draft.get("item"), dict) else {}
        item_type = str(item.get("type") or "short_answer")
        section = str(draft.get("section_key") or "")
        if item_type == "single_choice" or section == "part1":
            bucket = p1
        elif item_type == "true_false_4" or section == "part2":
            bucket = p2
        else:
            bucket = p3
        opts = tuple(
            (str(o[0]), str(o[1]))
            for o in (item.get("options") or ())
            if isinstance(o, (tuple, list)) and len(o) >= 2
        )
        bucket.append(
            ExamRenderItem(
                number=len(bucket) + 1,
                stem=str(item.get("stem") or ""),
                item_type=item_type,
                options=opts,
                statements=_as_statement_tuples(item.get("statements")),
                answer=str(item.get("answer") or ""),
                core_insight=str(item.get("core_insight") or ""),
                solution=tuple(item.get("solution") or ()),
                svg_override=str(item.get("svg") or ""),
            )
        )
    return build_exam_html(
        title=title,
        subtitle=subtitle,
        p1_items=p1,
        p2_items=p2,
        p3_items=p3,
        include_solutions=include_solutions,
    )
