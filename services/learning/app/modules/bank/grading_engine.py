"""Deterministic grading, answer-key stripping, AI/Web type normalization, and source masking.

Pure functions: no DB or network calls. No eval() is ever used for numeric evaluation.
"""

from __future__ import annotations

import ast
import hashlib
import json
import math
import random
import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from app.common.errors import AppError
from app.modules.exam_export.visual_contract import (
    VISUAL_KINDS,
    public_visual_block,
    validate_visual_block,
)

if TYPE_CHECKING:
    from app.integrations.document_client import GrantSnapshot

DEFAULT_TRUE_FALSE_SCALE = {0: 0.0, 1: 0.1, 2: 0.25, 3: 0.5, 4: 1.0}
MAX_SHORT_ANSWER_EQUIVALENTS = 5


def canonical_content_sha256(questions: list[dict[str, Any]], settings: dict[str, Any]) -> str:
    payload = json.dumps(
        {"questions": questions, "settings": settings},
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def normalize_question_type(raw_type: str) -> str:
    if raw_type == "true_false_4":
        return "true_false"
    if raw_type in {
        "single_choice",
        "multiple_choice",
        "true_false",
        "short_answer",
        "short_essay",
    }:
        return raw_type
    raise AppError(422)


def validate_thpt_short_answer_format(raw: str) -> bool:
    """Validate THPT 2025 Part III short-answer format (<= 4 chars from [-,0-9])."""
    val = raw.strip()
    if not val or len(val) > 4:
        return False
    if any(ch not in "-0123456789," for ch in val):
        return False
    if val.count("-") > 1 or ("-" in val and not val.startswith("-")):
        return False
    if val.count(",") > 1 or val.startswith((",", "-,")) or val.endswith(","):
        return False
    return _safe_eval_number(val) is not None


def _norm_text(value: str) -> str:
    cleaned = unicodedata.normalize("NFC", value).strip().lower()
    return re.sub(r"\s+", " ", cleaned)


def _safe_eval_number(raw: str) -> float | None:
    """Safely evaluate a plain number or simple arithmetic fraction (e.g. '3/4', '-2.5')."""
    text = raw.strip().replace(",", ".")
    if not text or len(text) > 64:
        return None
    try:
        node = ast.parse(text, mode="eval").body
    except SyntaxError:
        return None

    def _eval(n: ast.AST) -> float:
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(
            n.value, bool
        ):
            val = float(n.value)
            if not math.isfinite(val):
                raise ValueError("non-finite")
            return val
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.UAdd, ast.USub)):
            v = _eval(n.operand)
            return v if isinstance(n.op, ast.UAdd) else -v
        if isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            left, right = _eval(n.left), _eval(n.right)
            if isinstance(n.op, ast.Add):
                return left + right
            if isinstance(n.op, ast.Sub):
                return left - right
            if isinstance(n.op, ast.Mult):
                return left * right
            if right == 0:
                raise ValueError("div0")
            return left / right
        raise ValueError("unsupported")

    try:
        result = _eval(node)
    except ValueError:
        return None
    return result if math.isfinite(result) else None


MAX_ITEM_BLOCKS = 3
# Figures bound to an answer option come on top: at most one per option (five options).
MAX_OPTION_BLOCKS = 5
MAX_BLOCK_HEADERS = 12
MAX_BLOCK_ROWS = 50
MAX_BLOCK_CELL_CHARS = 300


def _image_ref(block: dict) -> dict[str, Any]:
    """A figure reference (never image bytes): Document serves it with live access rules."""
    caption = block.get("caption") or ""
    block_id = block.get("block_id")
    page = block.get("page")
    try:
        document_id = str(UUID(str(block.get("document_id"))))
        version_id = str(UUID(str(block.get("document_version_id"))))
    except ValueError as exc:
        raise AppError(422) from exc
    if (
        not isinstance(caption, str)
        or len(caption) > 300
        or not isinstance(block_id, str)
        or not 1 <= len(block_id) <= 200
        or (page is not None and (not isinstance(page, int) or page < 1))
    ):
        raise AppError(422)
    ref: dict[str, Any] = {
        "kind": "image",
        "caption": caption.strip(),
        "document_id": document_id,
        "document_version_id": version_id,
        "block_id": block_id,
    }
    if page:
        ref["page"] = page
    return ref


def public_block(block: object, *, audience: str = "student") -> dict[str, Any] | None:
    """One content block as ``audience`` may see it; ``None`` means "do not show" (fail closed).

    Dual-Target visuals (``variation_table`` / ``function_plot`` / ``chem_structure``) always go
    through ``public_visual_block``: a student never gets ``spec``/``engine`` nor a block placed
    in ``solution``, and a block that no longer validates is dropped. ``table``/``note``/``image``
    are unchanged (image access is decided by ``visible_blocks``); a student never receives a
    kind this service does not know.
    """
    if audience not in {"student", "teacher"}:
        raise ValueError(f"invalid_audience:{audience}")
    if not isinstance(block, dict):
        return None
    kind = block.get("kind")
    if kind in VISUAL_KINDS:
        return public_visual_block(block, audience=audience)
    if audience == "student" and kind not in ("table", "note", "image"):
        return None
    return block


def _public_blocks(blocks: object, audience: str) -> list[dict[str, Any]]:
    if not isinstance(blocks, list):
        return []
    shown = (public_block(block, audience=audience) for block in blocks)
    return [block for block in shown if block is not None]


def visible_blocks(
    blocks: object,
    grants: GrantSnapshot | None,
    *,
    include_library: bool = False,
    audience: str = "student",
) -> list[dict[str, Any]]:
    """``blocks`` a viewer may see now: a figure is kept only while its document is shared.

    Image rule (owner decision 08/12, P3): a figure follows its document's access. Students
    (and student-safe prints) see it only while the document is granted to the class
    (CLASS_GRANT); teacher views may also show the teacher's own library
    (``include_library``). Revoked or unknown → the block is removed, ids included.

    ``audience="student"`` (default, fail closed) also strips ``spec``/``engine`` from visuals and
    removes ``placement == "solution"`` visuals; teacher views and exports pass ``"teacher"``.
    """
    if not isinstance(blocks, list):
        return []
    allowed = {
        str(grant.document_id)
        for grant in (grants.grants if grants else ())
        if include_library or getattr(grant, "access_scope", "CLASS_GRANT") == "CLASS_GRANT"
    }
    return _public_blocks(
        [
            block
            for block in blocks
            if isinstance(block, dict)
            and (block.get("kind") != "image" or str(block.get("document_id")) in allowed)
        ],
        audience,
    )


def with_visible_blocks(
    question: dict,
    grants: GrantSnapshot | None,
    *,
    include_library: bool = False,
    audience: str = "student",
) -> dict:
    if "blocks" not in question:
        return question
    blocks = visible_blocks(
        question["blocks"], grants, include_library=include_library, audience=audience
    )
    out = {k: v for k, v in question.items() if k != "blocks"}
    if blocks:
        out["blocks"] = blocks
    return out


def _checked_visual(block: dict) -> dict[str, Any]:
    """A visual block that passed the shared contract (spec optional), else ``422``."""
    try:
        return validate_visual_block(block, require_spec=False)
    except (ValueError, TypeError, OverflowError, RecursionError) as exc:
        raise AppError(422) from exc


def check_visual_blocks(blocks: list[Any]) -> list[Any]:
    """Validate (and normalize) the visual blocks of a teacher-edited list; others pass through."""
    return [
        _checked_visual(block)
        if isinstance(block, dict) and block.get("kind") in VISUAL_KINDS
        else block
        for block in blocks
    ]


def check_option_bindings(blocks: object, option_ids: object) -> None:
    """422 when a visual bound to an option (``option_id``) names no option of the question.

    ``option_ids`` are the question's choice ids (empty for a question without options).
    """
    known = {str(o) for o in option_ids} if isinstance(option_ids, (list, tuple, set)) else set()
    seen: set[str] = set()
    for block in blocks if isinstance(blocks, list) else []:
        if isinstance(block, dict) and block.get("option_id") is not None:
            if block["option_id"] not in known or block["option_id"] in seen:
                raise AppError(422, "INVALID_VISUAL_OPTION")
            seen.add(block["option_id"])


# AI drafts name options before Learning gives them ids: ``answer:<i>`` is the i-th correct
# answer (``correct_answer`` is ``answer:0``) and ``distractor:<i>`` the i-th entry of
# ``distractors``, both counted in the AI item as sent.
def _ai_option_ref(kind: str, index: int) -> str:
    return f"{kind}:{index}"


def normalize_ai_blocks(raw: object) -> list[dict[str, Any]]:
    """Validate AI ``item.blocks``: evidence tables, figure references and visual blocks.

    Shape matches ``assessment.schemas.ContentBlock`` (kinds ``table`` / ``image`` and the
    Dual-Target visuals ``variation_table`` / ``function_plot`` / ``chem_structure``); anything
    else is refused rather than silently dropped, so a question never loses its data.
    """
    if raw in (None, []):
        return []
    if not isinstance(raw, list):
        raise AppError(422)
    bound = sum(1 for b in raw if isinstance(b, dict) and b.get("option_id") is not None)
    if len(raw) - bound > MAX_ITEM_BLOCKS or bound > MAX_OPTION_BLOCKS:
        raise AppError(422)
    blocks: list[dict[str, Any]] = []
    for block in raw:
        if isinstance(block, dict) and block.get("kind") == "image":
            blocks.append(_image_ref(block))
            continue
        if isinstance(block, dict) and block.get("kind") in VISUAL_KINDS:
            blocks.append(_checked_visual(block))
            continue
        if not isinstance(block, dict) or block.get("kind") != "table":
            raise AppError(422)
        caption = block.get("caption") or ""
        headers = block.get("headers")
        rows = block.get("rows")
        if (
            not isinstance(caption, str)
            or len(caption) > 300
            or not isinstance(headers, list)
            or not 1 <= len(headers) <= MAX_BLOCK_HEADERS
            or not isinstance(rows, list)
            or not 1 <= len(rows) <= MAX_BLOCK_ROWS
        ):
            raise AppError(422)
        cells = [*headers, *(c for r in rows if isinstance(r, list) for c in r)]
        if any(not isinstance(r, list) or len(r) != len(headers) for r in rows) or any(
            not isinstance(c, str) or len(c) > MAX_BLOCK_CELL_CHARS for c in cells
        ):
            raise AppError(422)
        blocks.append(
            {
                "kind": "table",
                "caption": caption.strip(),
                "headers": [h.strip() for h in headers],
                "rows": [[c.strip() for c in r] for r in rows],
            }
        )
    return blocks


def normalize_ai_item_to_bank(payload: dict[str, Any]) -> dict[str, Any]:
    """Convert AI export_payload item (services/rag/generation/tasks/quiz) to Learning bank format."""
    item = payload.get("item")
    if not isinstance(item, dict) or not isinstance(item.get("type"), str):
        raise AppError(422)
    qtype = normalize_question_type(item["type"])
    prompt = str(item.get("stem") or item.get("context") or item.get("prompt") or "").strip()
    if not prompt:
        raise AppError(422)
    explanation = str(item.get("explanation") or "").strip()
    rubric = str(item.get("rubric") or "").strip()
    model_answer = str(item.get("model_answer") or item.get("modelAnswer") or "").strip()

    body_json: dict[str, Any] = {}
    key_json: dict[str, Any] = {}
    option_refs: dict[str, str] = {}
    seed_bytes = hashlib.sha256(
        f"{payload.get('idempotency_key') or ''}|{prompt}".encode()
    ).digest()
    rng = random.Random(seed_bytes)

    if qtype == "single_choice":
        correct = str(item.get("correct_answer") or "").strip()
        raw_distractors = item.get("distractors") or []
        if not correct or not isinstance(raw_distractors, list):
            raise AppError(422)
        valid_distractors = [
            (
                str(d.get("text") if isinstance(d, dict) else d).strip(),
                str(d.get("misconception") or "") if isinstance(d, dict) else "",
                _ai_option_ref("distractor", i),
            )
            for i, d in enumerate(raw_distractors)
        ]
        valid_distractors = [(t, m, r) for t, m, r in valid_distractors if t]
        if not valid_distractors:
            raise AppError(422)
        entries = [(correct, True, ""), *((t, False, m) for t, m, _ in valid_distractors)]
        refs = [_ai_option_ref("answer", 0), *(r for _, _, r in valid_distractors)]
        order = list(range(len(entries)))
        rng.shuffle(order)
        entries = [entries[i] for i in order]
        option_refs = {refs[i]: f"opt-{pos + 1}" for pos, i in enumerate(order)}
        options = [
            {"id": f"opt-{i + 1}", "label": chr(ord("A") + i), "text": t}
            for i, (t, _, _) in enumerate(entries)
        ]
        body_json = {"options": options}
        correct_id = next(
            options[i]["id"] for i, (_, is_correct, _) in enumerate(entries) if is_correct
        )
        key_json = {
            "correct_option_id": correct_id,
            "distractor_misconceptions": {
                options[i]["id"]: misc
                for i, (_, is_correct, misc) in enumerate(entries)
                if not is_correct
            },
        }
    elif qtype == "multiple_choice":
        raw_corrects = item.get("correct_answers") or []
        raw_distractors = item.get("distractors") or []
        if not isinstance(raw_corrects, list) or not isinstance(raw_distractors, list):
            raise AppError(422)
        corrects_mc = [
            (str(c).strip(), _ai_option_ref("answer", i)) for i, c in enumerate(raw_corrects)
        ]
        corrects_mc = [(t, r) for t, r in corrects_mc if t]
        distractors_mc = [
            (
                str(d.get("text") if isinstance(d, dict) else d).strip(),
                _ai_option_ref("distractor", i),
            )
            for i, d in enumerate(raw_distractors)
        ]
        distractors_mc = [(t, r) for t, r in distractors_mc if t]
        if len(corrects_mc) < 2 or not distractors_mc:
            raise AppError(422)
        entries_mc = [(t, True) for t, _ in corrects_mc] + [(t, False) for t, _ in distractors_mc]
        refs = [r for _, r in corrects_mc] + [r for _, r in distractors_mc]
        order = list(range(len(entries_mc)))
        rng.shuffle(order)
        entries_mc = [entries_mc[i] for i in order]
        option_refs = {refs[i]: f"opt-{pos + 1}" for pos, i in enumerate(order)}
        options = [
            {"id": f"opt-{i + 1}", "label": chr(ord("A") + i), "text": t}
            for i, (t, _) in enumerate(entries_mc)
        ]
        body_json = {"options": options}
        key_json = {
            "correct_option_ids": [
                options[i]["id"] for i, (_, is_correct) in enumerate(entries_mc) if is_correct
            ]
        }
    elif qtype == "true_false":
        statements = item.get("statements") or []
        if not isinstance(statements, list) or not (1 <= len(statements) <= 4):
            raise AppError(422)
        normalized_stmts = []
        truth_map: dict[str, bool] = {}
        for idx, stmt in enumerate(statements):
            if not isinstance(stmt, dict) or not isinstance(stmt.get("truth"), bool):
                raise AppError(422)
            stmt_text = str(stmt.get("text") or "").strip()
            if not stmt_text:
                raise AppError(422)
            sid = f"stmt-{idx + 1}"
            normalized_stmts.append({"id": sid, "label": chr(ord("a") + idx), "text": stmt_text})
            truth_map[sid] = stmt["truth"]
        body_json = {"statements": normalized_stmts}
        key_json = {"statement_truths": truth_map}
    elif qtype == "short_essay":
        body_json = {"manual_grading_required": True}
        key_json = {"kind": "essay", "expected_answer": "", "accepted_answers": []}
    else:  # short_answer
        answer = item.get("answer")
        if isinstance(answer, dict):
            kind = answer.get("kind", "text")
            canonical = str(answer.get("value") or answer.get("canonical") or "").strip()
            if not canonical:
                raise AppError(422)
            accepted = [str(v).strip() for v in (answer.get("accepted") or []) if str(v).strip()]
            tolerance = answer.get("tolerance")
            body_json = {"manual_grading_required": False}
            key_json = {
                "kind": kind,
                "expected_answer": canonical,
                "accepted_answers": accepted[:MAX_SHORT_ANSWER_EQUIVALENTS],
                "tolerance": float(tolerance) if isinstance(tolerance, (int, float)) else 1e-6,
            }
        else:
            canonical = str(item.get("expected_answer") or "").strip()
            manual_required = bool(item.get("manual_grading_required", False))
            if not manual_required and not canonical:
                raise AppError(422)
            body_json = {"manual_grading_required": manual_required}
            key_json = {"kind": "text", "expected_answer": canonical, "accepted_answers": []}

    def _first_page(spans: object) -> int | None:
        if not isinstance(spans, list):
            return None
        for span in spans:
            if isinstance(span, dict) and type(span.get("page")) is int and span["page"] >= 1:
                return span["page"]
        return None

    sources = payload.get("sources") or []
    source_dicts = [src for src in sources if isinstance(src, dict)] if isinstance(sources, list) else []
    source_ref = None
    if source_dicts:
        first = source_dicts[0]
        primary_source_id = first.get("source_id")
        merged_spans: list[dict] = []
        for src in source_dicts:
            if primary_source_id is None or src.get("source_id") == primary_source_id:
                spans = src.get("source_spans")
                if isinstance(spans, list):
                    merged_spans.extend(s for s in spans if isinstance(s, dict))
        primary_page = _first_page(merged_spans)
        locator = first.get("locator") or (f"Trang {primary_page}" if primary_page else "")
        quotes: list[dict] = []
        seen_quotes: set[tuple[str | None, str]] = set()
        for src in source_dicts:
            raw_quote = src.get("quote")
            if not isinstance(raw_quote, str):
                continue
            clean_quote = raw_quote.strip()
            if not clean_quote:
                continue
            raw_label = src.get("statement_label")
            clean_label = raw_label.strip() if isinstance(raw_label, str) and raw_label.strip() else None
            key = (clean_label, clean_quote)
            if key in seen_quotes:
                continue
            seen_quotes.add(key)
            quote_entry: dict[str, Any] = {"quote": clean_quote}
            quote_page = _first_page(src.get("source_spans"))
            if quote_page is not None:
                quote_entry["pageNumber"] = quote_page
            if clean_label is not None:
                quote_entry["statementLabel"] = clean_label
            quotes.append(quote_entry)
            if len(quotes) >= 8:
                break
        source_ref = {
            "source_id": primary_source_id,
            "source_spans": merged_spans,
            "document_id": first.get("document_id"),
            "document_version_id": first.get("document_version_id"),
            "locator": locator,
        }
        if primary_page is not None:
            source_ref["pageNumber"] = primary_page
        doc_title = first.get("documentTitle") or first.get("title")
        if isinstance(doc_title, str) and doc_title.strip():
            source_ref["documentTitle"] = doc_title.strip()
        if quotes:
            source_ref["quotes"] = quotes
        if first.get("access_scope") in {"CLASS_GRANT", "TEACHER_LIBRARY"}:
            source_ref["access_scope"] = first["access_scope"]

    blocks = normalize_ai_blocks(item.get("blocks"))
    check_option_bindings(blocks, list(option_refs))  # AI refs, before they become ids
    for block in blocks:
        if block.get("option_id") is not None:
            block["option_id"] = option_refs[block["option_id"]]
    if blocks:
        body_json["blocks"] = blocks

    return {
        "type": qtype,
        "prompt": prompt,
        "body_json": body_json,
        "key_json": key_json,
        "explanation": explanation,
        "rubric": rubric,
        "model_answer": model_answer,
        "source_ref_json": source_ref,
    }


def strip_answer_keys(question: dict[str, Any], *, audience: str = "student") -> dict[str, Any]:
    """Produce a student-safe question snapshot without answer keys, solutions, or rubrics.

    ``blocks`` are filtered by ``public_block(..., audience)``: by default (student) visuals lose
    ``spec``/``engine`` and ``placement == "solution"`` visuals are removed.
    """
    qtype = normalize_question_type(str(question["type"]))
    base: dict[str, Any] = {
        "id": str(question["id"]),
        "type": qtype,
        "prompt": str(question["prompt"]),
        "points": float(question.get("points", 1.0)),
    }
    if question.get("topic"):
        base["topic"] = str(question["topic"])
    if question.get("sourceRef"):
        base["sourceRef"] = question["sourceRef"]
    if question.get("source"):
        base["source"] = question["source"]
    for field in (
        "sectionKey",
        "section_key",
        "groupId",
        "group_id",
        "cognitiveLevel",
        "cognitive_level",
        "topicPath",
        "topic_path",
        "answerFormat",
        "answer_format",
        "lockOptionOrder",
        "lock_option_order",
    ):
        if question.get(field) is not None:
            base[field] = question[field]
    if question.get("blocks") is not None:
        shown = _public_blocks(question["blocks"], audience)
        if shown or not question["blocks"]:
            base["blocks"] = shown

    if qtype in {"single_choice", "multiple_choice"}:
        base["options"] = [
            {
                "id": str(opt["id"]),
                "label": str(opt.get("label") or chr(ord("A") + idx)),
                "text": str(opt["text"]),
            }
            for idx, opt in enumerate(question.get("options") or [])
        ]
    elif qtype == "true_false":
        base["statements"] = [
            {
                "id": str(stmt["id"]),
                "label": str(stmt.get("label") or chr(ord("a") + idx)),
                "text": str(stmt["text"]),
            }
            for idx, stmt in enumerate(question.get("statements") or [])
        ]
    return base


def mask_source_ref(
    source_ref: dict[str, Any] | None, allowed_source_ids: frozenset[str] | None, allowed_doc_ids: frozenset[str] | None
) -> dict[str, Any] | None:
    """Check current Document grants; mask revoked source while preserving question and grade (H4/B7)."""
    if not source_ref:
        return None
    source_id = source_ref.get("source_id")
    doc_id = str(source_ref.get("documentId") or source_ref.get("document_id") or "")
    accessible = False
    if allowed_source_ids is not None and source_id:
        accessible = str(source_id) in allowed_source_ids
    elif allowed_doc_ids is not None and doc_id:
        accessible = doc_id in allowed_doc_ids
    if accessible:
        return {**source_ref, "isAccessible": True, "accessible": True}
    version = source_ref.get("versionNumber") or source_ref.get("version") or 1
    if not str(version).isdigit() or len(str(version)) > 9:
        version = 1
    return {
        "documentId": doc_id,
        "documentTitle": "Tài liệu không còn khả dụng",
        "title": "Tài liệu không còn khả dụng",
        "versionNumber": int(version),
        "version": int(version),
        "locator": "",
        "displayText": "Nguồn tài liệu đã bị thu hồi quyền truy cập",
        "isAccessible": False,
        "accessible": False,
    }


def mask_current_source(source: dict | None, grants: GrantSnapshot | None) -> dict | None:
    if not source:
        return None
    fields = {
        "id", "document_id", "documentId", "document_version_id", "documentVersionId",
        "source_id", "sourceId", "source_spans", "documentTitle", "title", "version_number",
        "version", "versionNumber", "locator", "displayText", "pageNumber", "quotes",
        "access_scope", "accessScope",
    }
    reference = {key: value for key, value in source.items() if key in fields}
    document_id = reference.get("documentId") or reference.get("document_id") or reference.get("id")
    source_id = reference.get("source_id") or reference.get("sourceId")
    version_id = reference.get("document_version_id") or reference.get("documentVersionId")
    version = reference.get("version_number") or reference.get("versionNumber") or reference.get("version")
    if document_id:
        reference["documentId"] = str(document_id)
    if source_id:
        reference["source_id"] = str(source_id)
    is_private = (
        reference.get("access_scope") == "TEACHER_LIBRARY"
        or reference.get("accessScope") == "TEACHER_LIBRARY"
    )
    class_grants = tuple(
        grant
        for grant in (grants.grants if grants else ())
        if getattr(grant, "access_scope", "CLASS_GRANT") == "CLASS_GRANT"
    )
    matching = [
        grant
        for grant in class_grants
        if (not document_id or str(grant.document_id) == str(document_id))
        and (not source_id or grant.source_id == source_id)
        and (not version_id or str(grant.document_version_id) == str(version_id))
        and (not version or str(grant.version_number) == str(version))
    ]
    if not matching and is_private:
        return None
    reference.pop("access_scope", None)
    reference.pop("accessScope", None)
    return mask_source_ref(
        reference,
        frozenset(grant.source_id for grant in matching),
        frozenset(str(grant.document_id) for grant in matching),
    )


@dataclass(frozen=True)
class QuestionGradeOutcome:
    score: float | None  # None indicates manual grading required or self-check essay
    max_score: float
    is_correct: bool | None
    requires_manual_grading: bool
    correct_answer_text: str
    student_answer_text: str
    is_self_check: bool = False


def grade_question(
    question: dict[str, Any],
    answer: dict[str, Any] | None,
    *,
    scoring_rules: dict[str, Any] | None = None,
    official: bool = False,
) -> QuestionGradeOutcome:
    """Grade one question across Practice and Official Assessment."""
    qtype = normalize_question_type(str(question["type"]))
    max_points = float(question.get("points", 1.0))
    rules = scoring_rules or {}

    if qtype == "single_choice":
        correct_id = str(
            question.get("correctOptionId")
            or (question.get("key")[0] if isinstance(question.get("key"), list) and question.get("key") else question.get("key") or "")
        )
        chosen = ""
        if isinstance(answer, dict):
            chosen = str(answer.get("singleChoiceValue") or answer.get("value") or "")
        options_map = {str(o["id"]): str(o.get("text", o["id"])) for o in (question.get("options") or [])}
        correct = bool(correct_id and chosen == correct_id)
        return QuestionGradeOutcome(
            score=max_points if correct else 0.0,
            max_score=max_points,
            is_correct=correct,
            requires_manual_grading=False,
            correct_answer_text=options_map.get(correct_id, correct_id),
            student_answer_text=options_map.get(chosen, chosen) if chosen else "",
        )

    if qtype == "multiple_choice":
        raw_correct = question.get("correctOptionIds") or question.get("key") or []
        correct_set = {str(x) for x in raw_correct} if isinstance(raw_correct, list) else set()
        raw_chosen = (
            answer.get("multipleChoiceValues")
            if isinstance(answer, dict) and answer.get("multipleChoiceValues") is not None
            else (answer.get("value") if isinstance(answer, dict) else [])
        )
        chosen_set = {str(x) for x in raw_chosen} if isinstance(raw_chosen, list) else set()
        options_map = {str(o["id"]): str(o.get("text", o["id"])) for o in (question.get("options") or [])}
        exact = bool(correct_set and chosen_set == correct_set)
        if exact:
            score = max_points
        elif rules.get("multiple_choice_partial") and correct_set:
            hits = len(chosen_set & correct_set)
            wrong = len(chosen_set - correct_set)
            score = round(max(0.0, (hits - wrong) / len(correct_set)) * max_points, 2)
        else:
            score = 0.0
        return QuestionGradeOutcome(
            score=score,
            max_score=max_points,
            is_correct=exact,
            requires_manual_grading=False,
            correct_answer_text=", ".join(options_map.get(x, x) for x in sorted(correct_set)),
            student_answer_text=", ".join(options_map.get(x, x) for x in sorted(chosen_set)),
        )

    if qtype == "true_false":
        statements = question.get("statements") or []
        key_map: dict[str, bool] = {}
        if isinstance(question.get("key"), dict):
            key_map = {str(k): bool(v) for k, v in question["key"].items()}
        else:
            for stmt in statements:
                if "isCorrect" in stmt and stmt["isCorrect"] is not None:
                    key_map[str(stmt["id"])] = bool(stmt["isCorrect"])
                elif "truth" in stmt and stmt["truth"] is not None:
                    key_map[str(stmt["id"])] = bool(stmt["truth"])
        raw_val = (
            answer.get("trueFalseValues")
            if isinstance(answer, dict) and answer.get("trueFalseValues") is not None
            else (answer.get("value") if isinstance(answer, dict) else {})
        )
        chosen_map = raw_val if isinstance(raw_val, dict) else {}
        total_stmts = len(key_map)
        matched = sum(
            1
            for sid, expected in key_map.items()
            if isinstance(chosen_map.get(sid), bool) and chosen_map[sid] is expected
        )
        all_correct = total_stmts > 0 and matched == total_stmts
        if total_stmts == 4 and rules.get("true_false_mode", "tiered_2025") == "tiered_2025":
            scale = rules.get("true_false_scale") or DEFAULT_TRUE_FALSE_SCALE
            ratio = float(scale.get(matched, scale.get(str(matched), 0.0)))
            score = round(max_points * ratio, 2)
        elif total_stmts > 0:
            score = round(max_points * (matched / total_stmts), 2)
        else:
            score = 0.0
        correct_text = "; ".join(
            f"{sid}: {'Đúng' if v else 'Sai'}" for sid, v in key_map.items()
        )
        student_text = "; ".join(
            f"{sid}: {'Đúng' if v else 'Sai'}"
            for sid, v in chosen_map.items()
            if isinstance(v, bool)
        )
        return QuestionGradeOutcome(
            score=score,
            max_score=max_points,
            is_correct=all_correct,
            requires_manual_grading=False,
            correct_answer_text=correct_text,
            student_answer_text=student_text,
        )

    if qtype == "short_essay":
        chosen_essay = ""
        if isinstance(answer, dict):
            chosen_essay = str(
                answer.get("essayValue")
                or answer.get("shortAnswerValue")
                or answer.get("value")
                or ""
            ).strip()
        model_answer = str(
            question.get("model_answer") or question.get("modelAnswer") or ""
        ).strip()
        return QuestionGradeOutcome(
            score=None,
            max_score=max_points,
            is_correct=None if not official else False,
            requires_manual_grading=bool(official),
            correct_answer_text=model_answer,
            student_answer_text=chosen_essay,
            is_self_check=not official,
        )

    # short_answer
    expected = str(question.get("expectedAnswer") or question.get("key") or "").strip()
    accepted = [
        str(v).strip()
        for v in (question.get("acceptedAnswers") or [])
        if str(v).strip()
    ][:MAX_SHORT_ANSWER_EQUIVALENTS]
    manual_flag = bool(question.get("manualGradingRequired", False))
    chosen_text = ""
    if isinstance(answer, dict):
        chosen_text = str(answer.get("shortAnswerValue") or answer.get("value") or "").strip()

    if official and manual_flag:
        return QuestionGradeOutcome(
            score=None,
            max_score=max_points,
            is_correct=False,
            requires_manual_grading=True,
            correct_answer_text=expected,
            student_answer_text=chosen_text,
        )

    candidates = [c for c in [expected, *accepted] if c]
    tol = float(question.get("tolerance", rules.get("numeric_tolerance", 1e-6)))
    matched = False
    if chosen_text and candidates:
        chosen_num = _safe_eval_number(chosen_text)
        for cand in candidates:
            cand_num = _safe_eval_number(cand)
            if chosen_num is not None and cand_num is not None:
                if abs(chosen_num - cand_num) <= max(tol, abs(cand_num) * 1e-6):
                    matched = True
                    break
            elif _norm_text(chosen_text) == _norm_text(cand):
                matched = True
                break

    if official and not matched and not expected:
        return QuestionGradeOutcome(
            score=None,
            max_score=max_points,
            is_correct=False,
            requires_manual_grading=True,
            correct_answer_text=expected,
            student_answer_text=chosen_text,
        )

    return QuestionGradeOutcome(
        score=max_points if matched else 0.0,
        max_score=max_points,
        is_correct=matched,
        requires_manual_grading=False,
        correct_answer_text=expected,
        student_answer_text=chosen_text,
    )
