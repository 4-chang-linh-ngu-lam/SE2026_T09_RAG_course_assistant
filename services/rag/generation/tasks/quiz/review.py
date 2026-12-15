"""Draft item lifecycle and the export payload for Learning (D1, §5.8).

AI-generated items stay drafts until a teacher accepts them; only ACCEPTED or
EDITED_ACCEPTED items may be exported. These are pure functions over plain
dicts: persistence, the reviewer's permission check and the Learning import API
belong to the AI service (TASK-018) and Learning (TASK-019), whose contracts are
not yet approved. The payload below is a PROPOSAL to agree with Learning.
"""
from __future__ import annotations

import math

from ....visual import VISUAL_KINDS, rebuild_visual_block
from ...contracts.errors import ContractError, clean_text, norm_key
from ...grounding.safe_math import MathError, close, evaluate, parse_number
from . import items as item_contracts
from .checks import find_latex_syntax_issues, item_text_fields
from .tables import valid_blocks

GENERATED, PASSED, FLAGGED, REJECTED_AUTO = "GENERATED", "PASSED", "FLAGGED", "REJECTED_AUTO"
ACCEPTED, EDITED_ACCEPTED, REJECTED, REGENERATE = "ACCEPTED", "EDITED_ACCEPTED", "REJECTED", "REGENERATE"
EXPORT_PENDING, EXPORTED, BLOCKED = "EXPORT_PENDING", "EXPORTED", "BLOCKED"

REJECT_REASONS = ("wrong_key", "ambiguous", "off_curriculum", "too_easy", "too_hard", "language",
                  "duplicate", "unsupported_by_source", "other")

TRANSITIONS = {
    GENERATED: {PASSED, FLAGGED, REJECTED_AUTO},
    PASSED: {ACCEPTED, EDITED_ACCEPTED, REJECTED, REGENERATE, BLOCKED},
    FLAGGED: {ACCEPTED, EDITED_ACCEPTED, REJECTED, REGENERATE, BLOCKED},
    REJECTED_AUTO: {REGENERATE, REJECTED},
    REGENERATE: {GENERATED},
    ACCEPTED: {EDITED_ACCEPTED, EXPORT_PENDING, BLOCKED, REJECTED},
    EDITED_ACCEPTED: {EDITED_ACCEPTED, EXPORT_PENDING, BLOCKED, REJECTED},
    EXPORT_PENDING: {EXPORTED, BLOCKED},
    REJECTED: set(), EXPORTED: set(), BLOCKED: set(),
}


def transition(draft: dict, new_status: str, **fields) -> dict:
    if new_status not in TRANSITIONS.get(draft["status"], set()):
        raise ValueError(f"invalid_transition:{draft['status']}->{new_status}")
    return {**draft, **fields, "status": new_status}


def review(draft: dict, decision: str, *, reviewer_id: str, reason: str | None = None,
           edited_item: dict | None = None) -> dict:
    """Apply a teacher decision: accept | edit | reject | regenerate."""
    if not reviewer_id:
        raise ValueError("reviewer_required")
    if decision == "accept":
        return transition(draft, ACCEPTED, reviewer_id=reviewer_id)
    if decision == "reject":
        if reason not in REJECT_REASONS:
            raise ValueError("reject_reason_required")
        return transition(draft, REJECTED, reviewer_id=reviewer_id, review_reason=reason)
    if decision == "regenerate":
        return transition(draft, REGENERATE, reviewer_id=reviewer_id, review_reason=reason)
    if decision == "edit":
        checked = validate_edit(draft["item"], edited_item)
        original_item = draft.get("original_item") or draft["item"]
        return transition(draft, EDITED_ACCEPTED, reviewer_id=reviewer_id, item=checked,
                          original_item=original_item, edited_after_generation=True)
    raise ValueError("invalid_decision")


def _engine_drawn(block: object) -> object:
    """A visual block as the engine draws it from its own spec (``computed`` is never taken
    from the client: it is what students and print see, and the answer checks read ``spec``).
    Tables and figure references pass through; a visual without a buildable spec is refused."""
    if not isinstance(block, dict) or block.get("kind") not in VISUAL_KINDS:
        return block
    try:
        return rebuild_visual_block(block)
    except (ImportError, ValueError):
        raise ContractError("edit_invalid_blocks") from None


def _bound_blocks(item: dict) -> list[dict]:
    """Figures bound to an option: ``option_id`` is ``answer:<i>`` (the i-th correct answer;
    ``correct_answer`` is ``answer:0``) or ``distractor:<i>``; Learning maps them to its ids."""
    return [b for b in item.get("blocks") or [] if isinstance(b, dict) and b.get("option_id") is not None]


def validate_edit(original: dict, edited: dict | None) -> dict:
    """Re-run the structural rules on a teacher edit; evidence stays as generated.

    The teacher owns edited content; the citation still points to the source the
    item was generated from and is marked ``edited_after_generation`` on export.
    """
    if not isinstance(edited, dict) or edited.get("type") != original["type"]:
        raise ContractError("edit_type_mismatch")
    # An evidence table printed with the question stays as generated unless the teacher
    # removes it ("blocks": []); its content is checked like generated tables.
    blocks = edited.get("blocks", original.get("blocks"))
    if blocks:
        if not valid_blocks(blocks, original.get("blocks") or []):
            raise ContractError("edit_invalid_blocks")
        edited = {**edited, "blocks": [_engine_drawn(b) for b in blocks]}
    else:
        edited = {k: v for k, v in edited.items() if k != "blocks"}
    item_type = original["type"]
    if item_type not in ("single_choice", "multiple_choice") and _bound_blocks(edited):
        raise ContractError("edit_invalid_blocks")  # only choice items have options
    texts = []
    if item_type in ("single_choice", "multiple_choice"):
        correct = [edited.get("correct_answer")] if item_type == "single_choice" else edited.get("correct_answers")
        if not isinstance(correct, list) or not all(isinstance(c, str) and c.strip() for c in correct):
            raise ContractError("edit_invalid_key")
        if item_type == "multiple_choice" and len(correct) < 2:
            raise ContractError("edit_invalid_key")
        distractors = edited.get("distractors")
        min_distractors = 2 if item_type == "single_choice" else 1
        if (not isinstance(distractors, list) or len(distractors) < min_distractors
                or len(correct) + len(distractors) > 5
                or not all(isinstance(d, dict) and isinstance(d.get("text"), str) and d["text"].strip() for d in distractors)):
            raise ContractError("edit_invalid_distractors")
        texts = correct + [d["text"] for d in distractors]
        item_contracts.distinct(texts)
        refs = {f"answer:{i}" for i in range(len(correct))} | {
            f"distractor:{i}" for i in range(len(distractors))
        }
        if any(b.get("option_id") not in refs for b in _bound_blocks(edited)):
            raise ContractError("edit_invalid_blocks")
    elif item_type == "true_false_4":
        statements = edited.get("statements")
        if (not isinstance(statements, list) or len(statements) != 4
                or not all(isinstance(s, dict) and isinstance(s.get("truth"), bool) for s in statements)):
            raise ContractError("edit_invalid_statements")
        texts = [s.get("text", "") for s in statements]
        item_contracts.distinct(texts, "duplicate_statements")
        if not 1 <= sum(s["truth"] for s in statements) <= 3:
            raise ContractError("true_false_balance")
    elif item_type == "short_answer":
        answer = edited.get("answer")
        if not isinstance(answer, dict) or answer.get("kind") not in ("number", "text"):
            raise ContractError("edit_invalid_answer")
        if answer["kind"] == "number":
            value_raw = answer.get("value")
            if not isinstance(value_raw, str) or not value_raw.strip():
                raise ContractError("edit_invalid_answer")
            value_str = value_raw.strip()
            try:
                number = parse_number(value_str)
            except MathError:
                raise ContractError("edit_invalid_answer") from None
            orig_answer = original.get("answer") if isinstance(original.get("answer"), dict) else {}
            orig_is_num = orig_answer.get("kind") == "number"
            max_tol = max(abs(number) * 0.05, 0.05)
            if "tolerance" in answer:
                raw_tol = answer["tolerance"]
                if isinstance(raw_tol, bool) or not isinstance(raw_tol, (int, float)):
                    raise ContractError("edit_invalid_answer")
                tolerance = float(raw_tol)
                if not math.isfinite(tolerance) or tolerance < 0.0 or tolerance > max_tol:
                    raise ContractError("edit_invalid_answer")
            else:
                orig_tol = orig_answer.get("tolerance", 0.0) if orig_is_num else 0.0
                tolerance = (
                    min(float(orig_tol), max_tol)
                    if isinstance(orig_tol, (int, float))
                    and not isinstance(orig_tol, bool)
                    and math.isfinite(float(orig_tol))
                    and float(orig_tol) >= 0.0
                    else 0.0
                )
            if "unit" in answer:
                raw_unit = answer["unit"]
                if not isinstance(raw_unit, str):
                    raise ContractError("edit_invalid_answer")
                unit = raw_unit.strip()
            else:
                raw_orig_unit = orig_answer.get("unit", "") if orig_is_num else ""
                unit = raw_orig_unit.strip() if isinstance(raw_orig_unit, str) else ""
            raw_comp = answer.get("computation", "")
            if not isinstance(raw_comp, str):
                raise ContractError("edit_invalid_answer")
            comp = raw_comp.strip()
            comp_verified = False
            if comp:
                try:
                    computed = evaluate(comp)
                except MathError:
                    computed = None
                if computed is not None and close(computed, number, max(tolerance, abs(number) * 1e-9)):
                    comp_verified = True
                elif (
                    orig_is_num
                    and isinstance(orig_answer.get("computation"), str)
                    and comp == orig_answer["computation"].strip()
                    and isinstance(orig_answer.get("value_number"), (int, float))
                    and not close(float(orig_answer["value_number"]), number, 1e-12)
                ):
                    comp = ""
            edited = {
                **edited,
                "answer": {
                    "kind": "number",
                    "value": value_str,
                    "value_number": number,
                    "unit": unit,
                    "tolerance": tolerance,
                    "computation": comp,
                    "computation_verified": comp_verified,
                },
            }
            texts = [value_str] + ([unit] if unit else [])
        else:
            main = clean_text(answer.get("value", ""), max_chars=80, code="edit_invalid_answer")
            raw_accepted = answer.get("accepted", [])
            if not isinstance(raw_accepted, list):
                raise ContractError("edit_invalid_answer")
            accepted = [clean_text(a, max_chars=80, code="edit_invalid_answer") for a in raw_accepted]
            keys = list(dict.fromkeys(norm_key(t) for t in [main, *accepted]))
            edited = {
                **edited,
                "answer": {
                    "kind": "text",
                    "value": main,
                    "accepted": accepted,
                    "match_keys": keys,
                },
            }
            texts = [main, *accepted]
    elif item_type == "short_essay":
        if any(key in edited for key in ("answer", "answer_key", "correct_answer", "correct_answers")):
            raise ContractError("essay_answer_key_forbidden")
        texts = [edited.get("stem", ""), edited.get("rubric", "")]
        if "model_answer" in edited:
            ma = edited["model_answer"]
            if not isinstance(ma, str) or not item_contracts.latex_balanced(ma):
                raise ContractError("edit_invalid_text")
    required_texts = texts + [edited.get("stem") or edited.get("context") or ""]
    has_original_explanation = (
        isinstance(original.get("explanation"), str) and bool(original["explanation"].strip())
    )
    if item_type != "short_essay":
        if has_original_explanation:
            required_texts.append(edited.get("explanation", ""))
        elif "explanation" in edited:
            expl = edited["explanation"]
            if not isinstance(expl, str) or not item_contracts.latex_balanced(expl):
                raise ContractError("edit_invalid_text")
    for text in required_texts:
        if not isinstance(text, str) or not text.strip() or not item_contracts.latex_balanced(text):
            raise ContractError("edit_invalid_text")
    # Same LaTeX allowlist as generation and the exam printer: an edit cannot reintroduce
    # notation that would block the PDF export.
    if find_latex_syntax_issues(item_text_fields(edited)):
        raise ContractError("edit_invalid_text")
    if item_type == "true_false_4":
        orig_statements = original.get("statements") or []
        merged_statements = []
        for idx, stmt in enumerate(edited["statements"]):
            orig_ev = orig_statements[idx].get("evidence", []) if idx < len(orig_statements) else []
            merged_statements.append({**stmt, "evidence": orig_ev or stmt.get("evidence", [])})
        out = {**edited, "statements": merged_statements}
        out.setdefault("explanation", "")
        if "evidence" in original:
            out["evidence"] = original["evidence"]
        return out
    if item_type != "short_essay":
        base = {"explanation": ""}
    elif original.get("model_answer"):
        base = {"model_answer": original["model_answer"]}
    else:
        base = {}
    return {**base, **edited, "evidence": original.get("evidence", edited.get("evidence", []))}


def _export_source_entry(cite: dict, statement_label: str | None = None) -> dict:
    entry = {"source_id": cite["source_id"], "source_spans": cite["source_spans"]}
    if isinstance(cite.get("quote"), str) and cite["quote"].strip():
        entry["quote"] = cite["quote"].strip()
    if statement_label is not None:
        entry["statement_label"] = statement_label
    return entry


def export_payload(draft: dict, *, job: dict, approved_by: str) -> dict:
    """Payload for the Learning import call; idempotency key = draft id."""
    if draft["status"] not in (ACCEPTED, EDITED_ACCEPTED):
        raise ValueError("only_accepted_items_export")
    provenance = draft.get("provenance") or {}
    item = draft["item"]
    sources: list[dict] = []
    if item.get("statements"):
        for idx, statement in enumerate(item.get("statements", [])):
            label = chr(ord("a") + idx)
            for cite in statement.get("evidence", []):
                sources.append(_export_source_entry(cite, statement_label=label))
    if not sources:
        sources = [_export_source_entry(cite) for cite in item.get("evidence") or []]
    return {
        "idempotency_key": draft["id"],
        "item": {k: v for k, v in item.items() if k != "evidence"},
        "level": draft["level"],
        "generated_by": "AI", "approved_by": approved_by,
        "edited_after_generation": draft["status"] == EDITED_ACCEPTED,
        "provenance": {"job_id": job["id"] if "id" in job else job["job_id"], "item_draft_id": draft["id"],
                       "task_version": provenance.get("task_version"),
                       "model_sha256": provenance.get("model_sha256"), "seed": draft.get("seed"),
                       "evidence_sha256": provenance.get("evidence_sha256")},
        "sources": sources,
    }
