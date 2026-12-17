"""Exam-level cross-part coherence, anti-leakage, and balance critic."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from ...contracts.errors import norm_key
from .assemble import key_position_histogram
from .blueprint import QuizSpec
from .presets import default_section_key
from .review import FLAGGED, PASSED, REJECTED_AUTO

_WORDS_RE = re.compile(r"\w+", re.UNICODE)


def _word_ngrams(text: str, n: int = 3) -> tuple[set[tuple[str, ...]], set[str]]:
    words = [w.casefold() for w in _WORDS_RE.findall(unicodedata.normalize("NFC", text))]
    if len(words) < n:
        return set(), set(words)
    return {tuple(words[i : i + n]) for i in range(len(words) - n + 1)}, set(words)


def _answer_claims(item: dict) -> list[str]:
    qtype = item.get("type")
    if qtype == "single_choice":
        val = str(item.get("correct_answer") or "").strip()
        return [val] if val else []
    if qtype == "multiple_choice":
        return [str(v).strip() for v in (item.get("correct_answers") or []) if str(v).strip()]
    if qtype == "true_false_4":
        return [
            str(s.get("text") or "").strip()
            for s in (item.get("statements") or [])
            if isinstance(s, dict) and s.get("truth") and str(s.get("text") or "").strip()
        ]
    if qtype == "short_answer":
        ans = item.get("answer")
        if isinstance(ans, dict) and str(ans.get("value") or "").strip():
            return [str(ans["value"]).strip()]
    return []


def _probe_texts(item: dict) -> list[str]:
    out: list[str] = []
    stem = str(item.get("stem") or item.get("context") or "").strip()
    if stem:
        out.append(stem)
    if item.get("type") == "true_false_4":
        for stmt in item.get("statements") or []:
            if isinstance(stmt, dict) and str(stmt.get("text") or "").strip():
                out.append(str(stmt["text"]).strip())
    return out


def _section_for(draft: dict) -> str:
    sec = draft.get("section_key")
    if isinstance(sec, str) and sec.strip():
        return sec.strip()
    return default_section_key(str(draft.get("type") or ""))


def evaluate_exam(
    drafts: list[dict],
    spec: QuizSpec,
    layouts: list[dict],
    *,
    embed=None,
    shortages: list[dict] | None = None,
) -> dict[str, Any]:
    """Run whole-exam checks across all sections (overlap, leakage, point/key balance)."""
    flags_by_slot: dict[str, set[str]] = {}
    usable = [
        d
        for d in drafts
        if isinstance(d.get("item"), dict) and d.get("status") != REJECTED_AUTO
    ]

    # 1. Cross-part fact overlap (a fact ID appearing in >1 section_key within a form).
    # Legacy unsectioned quizzes with allow_fact_reuse=True intentionally reuse facts.
    has_explicit_sections = any(r.section_key for r in spec.matrix)
    fact_first_section: dict[tuple[int, str], str] = {}
    if has_explicit_sections or not spec.options.allow_fact_reuse:
        for draft in usable:
            form_idx = int(draft.get("form_index") or 1)
            sec_key = _section_for(draft)
            for fid in draft.get("fact_ids") or []:
                f_key = (form_idx, str(fid))
                prev_sec = fact_first_section.get(f_key)
                if prev_sec is None:
                    fact_first_section[f_key] = sec_key
                elif prev_sec != sec_key:
                    flags_by_slot.setdefault(draft["slot_id"], set()).add(
                        "cross_part_fact_overlap"
                    )

    # 2. Cross-part answer leakage
    claim_entries: list[tuple[dict, str, str]] = []
    probe_entries: list[tuple[dict, str, str]] = []
    for draft in usable:
        sec_key = _section_for(draft)
        item = draft["item"]
        for claim in _answer_claims(item):
            claim_entries.append((draft, sec_key, claim))
        for probe in _probe_texts(item):
            probe_entries.append((draft, sec_key, probe))

    cosine_vectors: dict[str, list[float]] = {}
    if embed is not None and claim_entries and probe_entries:
        unique_texts = list(
            dict.fromkeys([*(c[2] for c in claim_entries), *(p[2] for p in probe_entries)])
        )
        try:
            encoded = embed(unique_texts)
        except (ValueError, RuntimeError, TimeoutError, OSError):
            encoded = None
        if encoded is not None:
            for txt, vec in zip(unique_texts, encoded):
                norm = sum(v * v for v in vec) ** 0.5 or 1.0
                cosine_vectors[txt] = [v / norm for v in vec]

    for c_draft, c_sec, c_text in claim_entries:
        c_form = int(c_draft.get("form_index") or 1)
        c_norm = norm_key(c_text)
        c_grams, c_words = _word_ngrams(c_text)
        c_vec = cosine_vectors.get(c_text)
        for p_draft, p_sec, p_text in probe_entries:
            del p_sec
            if p_draft["slot_id"] == c_draft["slot_id"] or int(p_draft.get("form_index") or 1) != c_form:
                continue
            leaked = False
            if c_vec is not None and p_text in cosine_vectors:
                sim = sum(a * b for a, b in zip(c_vec, cosine_vectors[p_text]))
                if sim >= 0.86:
                    leaked = True
            if not leaked and len(c_norm) >= 12 and c_norm in norm_key(p_text):
                leaked = True
            if not leaked and c_grams:
                p_grams, p_words = _word_ngrams(p_text)
                if p_grams:
                    inter = len(c_grams & p_grams)
                    union = len(c_grams | p_grams)
                    shared_words = len(c_words & p_words)
                    if union > 0 and shared_words >= 3 and (inter / union) >= 0.45:
                        leaked = True
            if leaked:
                flags_by_slot.setdefault(p_draft["slot_id"], set()).add("possible_answer_leakage")

    # 3. Aggregated metrics across sections, levels, points, flags, and key histogram
    counts_by_section: dict[str, int] = {}
    points_by_section: dict[str, float] = {}
    counts_by_level = {"biet": 0, "hieu": 0, "van_dung": 0}
    requested_by_level = {"biet": 0, "hieu": 0, "van_dung": 0}
    for row in spec.matrix:
        if row.level in requested_by_level:
            requested_by_level[row.level] += int(row.count) * int(spec.options.parallel_forms)
    total_points = 0.0
    latex_issue_slots: list[str] = []
    thpt_numeric_issue_slots: list[str] = []
    duplicate_slots: list[str] = []
    equivalent_option_slots: list[str] = []
    trivial_tf_slots: list[str] = []
    visual_missing_slots: list[str] = []
    flagged_count = 0
    rejected_count = 0

    for draft in drafts:
        slot_id = str(draft["slot_id"])
        combined_flags = set(draft.get("flags") or []) | flags_by_slot.get(slot_id, set())
        if "latex_math_syntax_issue" in combined_flags:
            latex_issue_slots.append(slot_id)
        if "thpt_4char_numeric_invalid" in combined_flags:
            thpt_numeric_issue_slots.append(slot_id)
        if "near_duplicate" in combined_flags:
            duplicate_slots.append(slot_id)
        if "equivalent_numeric_options" in combined_flags:
            equivalent_option_slots.append(slot_id)
        if "true_false_trivial_negation_pair" in combined_flags:
            trivial_tf_slots.append(slot_id)
        if "visual_requested_missing" in combined_flags:
            visual_missing_slots.append(slot_id)

        if draft.get("status") == REJECTED_AUTO or draft.get("item") is None:
            rejected_count += 1
            continue
        if draft.get("status") == FLAGGED or (draft.get("status") == PASSED and flags_by_slot.get(slot_id)):
            flagged_count += 1

        sec_key = _section_for(draft)
        pts = float(draft["points"]) if draft.get("points") is not None else 1.0
        counts_by_section[sec_key] = counts_by_section.get(sec_key, 0) + 1
        points_by_section[sec_key] = round(points_by_section.get(sec_key, 0.0) + pts, 2)
        total_points = round(total_points + pts, 2)
        lvl = draft.get("level")
        if lvl in counts_by_level:
            counts_by_level[lvl] += 1

    key_positions = key_position_histogram(layouts)
    total_sc = sum(key_positions.values())
    key_distribution_skewed = bool(
        total_sc >= 8 and max(key_positions.values(), default=0) / total_sc > 0.45
    )

    warnings: list[str] = []
    if shortages:
        warnings.append("blueprint_shortages")
    if key_distribution_skewed:
        warnings.append("key_distribution_skewed")
    if any("possible_answer_leakage" in fs for fs in flags_by_slot.values()):
        warnings.append("possible_answer_leakage")
    if any("cross_part_fact_overlap" in fs for fs in flags_by_slot.values()):
        warnings.append("cross_part_fact_overlap")
    if latex_issue_slots:
        warnings.append("latex_math_syntax_issues")
    if thpt_numeric_issue_slots:
        warnings.append("thpt_4char_numeric_issues")
    if trivial_tf_slots:
        warnings.append("trivial_true_false_pairs")
    if visual_missing_slots:
        warnings.append("visual_requested_missing")

    return {
        "total_items": len(drafts),
        "usable_items": len(usable),
        "flagged_items": flagged_count,
        "rejected_items": rejected_count,
        "total_points": total_points,
        "points_by_section": points_by_section,
        "counts_by_section": counts_by_section,
        "counts_by_level": counts_by_level,
        "requested_by_level": requested_by_level,
        "key_positions": key_positions,
        "key_distribution_skewed": key_distribution_skewed,
        "latex_issue_slots": latex_issue_slots,
        "thpt_numeric_issue_slots": thpt_numeric_issue_slots,
        "duplicate_slots": duplicate_slots,
        "equivalent_option_slots": equivalent_option_slots,
        "trivial_tf_slots": trivial_tf_slots,
        "visual_missing_slots": visual_missing_slots,
        "shortage_count": len(shortages or []),
        "warnings": warnings,
        "flags_by_slot": {slot: sorted(fs) for slot, fs in flags_by_slot.items()},
    }
