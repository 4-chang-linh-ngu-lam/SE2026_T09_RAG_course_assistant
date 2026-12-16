"""Zero-LLM pre-flight coverage analysis for large THPT exam blueprints."""

from __future__ import annotations

from typing import Any

from ....search.retrieval_lexical import accent_fold
from .blueprint import QuizSpec, row_source_units, visual_subject_domain
from .facts import cache_key
from .job import is_content_rich
from .presets import default_section_key


def _section_label(section: object) -> str:
    if isinstance(section, (tuple, list)):
        return " > ".join(str(p) for p in section)
    return str(section)


def _norm_bank_type(item_type: str) -> str:
    return "true_false" if item_type == "true_false_4" else item_type


def _matching_bank_count(bank_summary: dict | None, section: object, item_type: str) -> int:
    if not isinstance(bank_summary, dict):
        return 0
    rows = bank_summary.get("by_topic_type") or []
    target_type = _norm_bank_type(item_type)
    sec_folded = accent_fold(_section_label(section))
    last_folded = accent_fold(
        str(section[-1]) if isinstance(section, (tuple, list)) and section else _section_label(section)
    )
    total = 0
    for entry in rows:
        if not isinstance(entry, dict) or entry.get("type") != target_type:
            continue
        topic = accent_fold(str(entry.get("topic") or "").strip())
        # Bank items without a topic cannot be attributed to a row; counting them
        # for every row would overstate coverage.
        if topic and (topic in sec_folded or last_folded in topic or sec_folded in topic):
            total += int(entry.get("count") or 0)
    return total


def analyze_coverage(
    spec: QuizSpec,
    units,
    cached_facts_by_key: dict[str, list[dict]],
    *,
    use_sentence_ids: bool = False,
    matched_units_by_row: dict[int, list] | None = None,
    bank_summary: dict | None = None,
) -> dict[str, Any]:
    """Inspect fact cache and document coverage for every matrix cell before running LLMs."""
    from .blueprint import in_scope

    scoped = [u for u in units if in_scope(u, spec.scope)]
    forms = spec.options.parallel_forms
    rows_out: list[dict[str, Any]] = []
    points_by_section: dict[str, float] = {}
    unique_cached_keys: set[str] = set()
    unique_uncached_keys: set[str] = set()
    total_requested = 0
    total_points = 0.0
    total_extract_calls = 0
    total_item_calls = 0
    hard_shortage = False
    has_visual_domain = visual_subject_domain(spec.subject) is not None

    for row_index, row in enumerate(spec.matrix):
        row_units = row_source_units(spec, row_index, scoped, matched_units_by_row)
        requested = row.count * forms
        sec_key = row.section_key or default_section_key(row.type)
        row_points = float(row.points) if row.points is not None else 1.0
        total_requested += requested
        row_pts_sum = round(requested * row_points, 2)
        total_points = round(total_points + row_pts_sum, 2)
        points_by_section[sec_key] = round(points_by_section.get(sec_key, 0.0) + row_pts_sum, 2)

        seen_row_keys: set[str] = set()
        cached_units = 0
        uncached_units = 0
        rich_units = 0
        by_level = {"biet": 0, "hieu": 0, "van_dung": 0}
        cached_facts_total = 0

        for unit in row_units:
            if is_content_rich(unit):
                rich_units += 1
            ckey = cache_key(unit, use_sentence_ids=use_sentence_ids)
            if ckey in seen_row_keys:
                continue
            seen_row_keys.add(ckey)
            if ckey in cached_facts_by_key:
                cached_units += 1
                unique_cached_keys.add(ckey)
                facts = cached_facts_by_key[ckey]
                cached_facts_total += len(facts)
                for f in facts:
                    lvl = f.get("level_hint")
                    if lvl in by_level:
                        by_level[lvl] += 1
            else:
                uncached_units += 1
                unique_uncached_keys.add(ckey)

        bank_candidates = _matching_bank_count(bank_summary, row.section, row.type)
        matching_level = by_level.get(row.level, 0)

        if len(row_units) == 0 or (
            uncached_units == 0 and cached_facts_total < requested and not spec.options.allow_fact_reuse
        ):
            status = "shortage"
            hard_shortage = True
        elif uncached_units > 0 and cached_facts_total < requested:
            status = "uncached"
        elif matching_level < requested and not spec.options.allow_fact_reuse:
            status = "tight"
        else:
            status = "ok"

        est_extract = min(uncached_units, max(requested * 3, 6)) if status == "uncached" else 0
        est_items = requested * (2 if row.type == "short_essay" else 3)
        if has_visual_domain and row.visual_mode in ("prefer", "required"):
            est_items += requested
        total_extract_calls += est_extract
        total_item_calls += est_items

        rows_out.append(
            {
                "row_index": row_index,
                "section": list(row.section) if isinstance(row.section, tuple) else row.section,
                "section_key": sec_key,
                "type": row.type,
                "level": row.level,
                "source": row.source,
                "visual_mode": row.visual_mode,
                "requested": requested,
                "points_per_item": row_points,
                "available_units": len(row_units),
                "content_rich_units": rich_units,
                "cached_units": cached_units,
                "uncached_units": uncached_units,
                "cached_facts_total": cached_facts_total,
                "cached_facts_by_level": by_level,
                "bank_candidates": bank_candidates,
                "status": status,
                "estimated_extract_calls": est_extract,
                "estimated_item_calls": est_items,
            }
        )

    return {
        "rows": rows_out,
        "summary": {
            "total_requested": total_requested,
            "total_points": total_points,
            "points_by_section": points_by_section,
            "scoped_units_total": len(scoped),
            "cached_units_total": len(unique_cached_keys),
            "uncached_units_total": len(unique_uncached_keys),
            "estimated_llm_calls": total_extract_calls + total_item_calls,
            "has_hard_shortage": hard_shortage,
            "ready_to_generate": not hard_shortage,
            "bank_total_items": int(bank_summary.get("total_items") or 0)
            if isinstance(bank_summary, dict)
            else 0,
        },
    }
