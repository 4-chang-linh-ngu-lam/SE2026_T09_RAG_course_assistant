"""Render validated answers for display, and mask revoked sources in history.

The model only ever emits ``S{i}`` ids and exact quotes. Document names and
page/slide/section locations come from the service's ``locate`` callback, which
maps immutable source spans to the document version the class may read (C2).
History is re-checked against current grants at read time (H4).
"""
from __future__ import annotations

import re

_VN_DIACRITICS_RE = re.compile(
    r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]",
    re.IGNORECASE,
)
_INLINE_CODE_SPLIT_RE = re.compile(r"(`[^`\n]+?`)")
_INLINE_DOUBLE_DOLLAR_RE = re.compile(r"\$\$([^$\n]+?)\$\$")
_INLINE_SINGLE_DOLLAR_RE = re.compile(r"(?<!\$)\$(?!\$)([^$\n]+?)(?<!\$)\$(?!\$)")
_EXISTING_MATH_SPAN_RE = re.compile(r"(\$[^$\n]+?\$|\\\([^\n]+?\\\))")
_BARE_SCRIPT_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_\\$])([A-Za-z](?:_\{[A-Za-z0-9,+\-']+\}|\^\{[A-Za-z0-9,+\-']+\})+)(?![A-Za-z0-9_\\$])"
)
_NON_MATH_DOLLAR_RE = re.compile(r"^\d+(?:[.,]\d+)?(?:\s+[A-Za-z]{2,})*$")


def _normalize_prose_segment(segment: str) -> str:
    def _replace_double(match: re.Match[str]) -> str:
        inner = match.group(1).strip()
        if not inner or _VN_DIACRITICS_RE.search(inner):
            return match.group(0)
        return f"${inner}$"

    def _trim_single(match: re.Match[str]) -> str:
        raw_inner = match.group(1)
        stripped = raw_inner.strip()
        if (
            raw_inner == stripped
            or not stripped
            or _VN_DIACRITICS_RE.search(stripped)
            or _NON_MATH_DOLLAR_RE.fullmatch(stripped)
        ):
            return match.group(0)
        return f"${stripped}$"

    out = _INLINE_DOUBLE_DOLLAR_RE.sub(_replace_double, segment)
    out = _INLINE_SINGLE_DOLLAR_RE.sub(_trim_single, out)

    parts = _EXISTING_MATH_SPAN_RE.split(out)
    for idx in range(0, len(parts), 2):
        parts[idx] = _BARE_SCRIPT_TOKEN_RE.sub(lambda m: f"${m.group(1)}$", parts[idx])
    return "".join(parts)


def normalize_tutor_latex(text: str) -> str:
    """Normalize malformed inline LaTeX in tutor claims without altering code spans or display blocks."""
    if not isinstance(text, str) or not text:
        return text

    lines = text.split("\n")
    out_lines: list[str] = []
    in_display_block = False
    for line in lines:
        stripped = line.strip()
        if stripped in ("$$", r"\[", r"\]"):
            in_display_block = stripped == r"\[" or (stripped == "$$" and not in_display_block)
            out_lines.append(line)
            continue
        if in_display_block:
            out_lines.append(line)
            continue
        if (
            len(stripped) > 4
            and stripped.startswith("$$")
            and stripped.endswith("$$")
            and stripped.count("$$") == 2
        ):
            inner = stripped[2:-2].strip()
            out_lines.append(f"$${inner}$$" if inner else line)
            continue
        if len(stripped) > 4 and stripped.startswith(r"\[") and stripped.endswith(r"\]"):
            out_lines.append(line)
            continue

        segments = _INLINE_CODE_SPLIT_RE.split(line)
        for idx in range(0, len(segments), 2):
            if segments[idx]:
                segments[idx] = _normalize_prose_segment(segments[idx])
        out_lines.append("".join(segments))
    return "\n".join(out_lines)

GENERAL_LABEL = "Kiến thức phổ thông chung (ngoài tài liệu lớp)"
COMPUTED_LABEL = "Tính toán xác minh tự động"
FIGURE_READING_LABEL = "Đọc từ hình (tự động, có thể sai)"
RECAP_LABEL = "Tổng hợp mạch hội thoại phiên học"
CHECK_QUESTION_LABEL = "Câu hỏi kiểm tra nhanh"
STATUS_NOTICE = {
    "answered": None,
    "partially_answered": "Tài liệu của lớp mới trả lời được một phần câu hỏi; những phần chưa có trong tài liệu được ghi rõ bên dưới.",
    "insufficient_evidence": "Tài liệu của lớp không có đủ căn cứ để trả lời câu hỏi này.",
}
REFUSAL_NOTICE = {
    "no_evidence": "Tài liệu của lớp không có đủ căn cứ để trả lời câu hỏi này.",
    "insufficient_evidence_input": "Tài liệu của lớp không có đủ căn cứ để trả lời câu hỏi này.",
    "out_of_scope": "Câu hỏi nằm ngoài phạm vi học tập của lớp học.",
    "safety_blocked": "Lumi chỉ hỗ trợ nội dung học tập an toàn và phù hợp lứa tuổi học sinh. Nếu em đang gặp khó khăn hoặc cần hỗ trợ khẩn cấp, hãy trao đổi ngay với thầy cô, gia đình hoặc người lớn đáng tin cậy nhé.",
    "document_unavailable": "Không thể tải nội dung tài liệu của lớp từ hệ thống lúc này. Bạn hãy thử lại sau.",
    "deadline_exceeded": "Hệ thống xử lý quá thời gian cho phép. Bạn hãy thử gửi lại câu hỏi nhé.",
    "generator_busy": "Hệ thống AI đang bận. Bạn hãy thử gửi lại sau ít giây nhé.",
    "generator_unavailable": "Hệ thống AI tạm thời gián đoạn. Bạn hãy thử gửi lại sau ít giây nhé.",
    "judge_deadline_exceeded": "Quá thời gian kiểm chứng câu trả lời từ tài liệu. Bạn hãy thử lại hoặc hỏi cụ thể hơn nhé.",
    "judge_unavailable": "Không thể kiểm chứng câu trả lời lúc này. Bạn hãy thử gửi lại sau ít giây nhé.",
}
MODEL_ERROR_NOTICE = "Lumi gặp lỗi khi xử lý câu trả lời từ tài liệu. Bạn hãy thử gửi lại câu hỏi."


def _apply_connector(text: str, connector: str | None) -> str:
    if not isinstance(text, str) or not text:
        return text
    if not isinstance(connector, str) or not connector.strip():
        return text
    conn = connector.strip()
    if text.casefold().startswith(conn.casefold()):
        return text
    body = (
        text[0].lower() + text[1:]
        if len(text) >= 2 and text[0].isupper() and text[1].islower()
        else text
    )
    return f"{conn}, {body}"


def figure_of(cite: dict) -> dict | None:
    """The figure a citation reads from (BUSINESS_RULES C7), or ``None`` for printed text."""
    for span in cite.get("source_spans") or ():
        if isinstance(span, dict) and isinstance(span.get("figure"), dict):
            return span["figure"]
    return None


def _render_cite(cite: dict, locate) -> dict:
    figure = figure_of(cite)
    if figure is not None:
        # The quote is the machine reading, not document text: the citation points at
        # the figure itself and is labelled, never shown as a verbatim excerpt.
        return {
            "source_id": cite["source_id"],
            "quote": cite["quote"],
            "source_spans": cite["source_spans"],
            "kind": "figure_reading",
            "label": FIGURE_READING_LABEL,
            "figure": {k: figure[k] for k in ("document_version_id", "block_id", "page") if k in figure},
            "location": None,
        }
    return {
        "source_id": cite["source_id"],
        "quote": cite["quote"],
        "source_spans": cite["source_spans"],
        "location": locate(cite["source_id"], cite["source_spans"]),
    }


def render_answer(answer: dict, locate) -> dict:
    """``locate(source_id, source_spans) -> dict | None`` supplies document and page.

    A citation whose location cannot be resolved keeps its quote but gets
    ``location: None``; the UI must not invent a page for it.
    """
    claims = []
    for claim in answer["claims"]:
        joined = _apply_connector(claim["text"], claim.get("connector"))
        rendered = {
            "text": normalize_tutor_latex(joined),
            "basis": claim["basis"],
            "citations": [],
        }
        if claim["basis"] == "general":
            rendered["label"] = GENERAL_LABEL
        elif claim["basis"] == "computed":
            rendered["label"] = COMPUTED_LABEL
            claims.append(rendered)
            continue
        for cite in claim.get("evidence") or ():
            rendered["citations"].append(_render_cite(cite, locate))
        if claim["basis"] == "source" and any(c.get("kind") == "figure_reading" for c in rendered["citations"]):
            rendered["label"] = FIGURE_READING_LABEL
        claims.append(rendered)
    status = answer["status"]
    refusal_reason = answer.get("refusal_reason")
    if status == "insufficient_evidence" and isinstance(refusal_reason, str) and refusal_reason:
        notice = REFUSAL_NOTICE.get(refusal_reason, MODEL_ERROR_NOTICE)
    else:
        notice = STATUS_NOTICE[status]
    out: dict = {
        "status": status,
        "notice": notice,
        "claims": claims,
        "missing_parts": list(answer.get("missing_parts", [])),
    }
    raw_cq = answer.get("check_question")
    if (
        status in ("answered", "partially_answered")
        and claims
        and isinstance(raw_cq, str)
        and raw_cq.strip()
    ):
        cq_text = normalize_tutor_latex(raw_cq.strip())
        out["check_question"] = cq_text
        claims.append(
            {
                "text": cq_text,
                "basis": "general",
                "label": CHECK_QUESTION_LABEL,
                "citations": [],
            }
        )
    if status == "insufficient_evidence" and isinstance(refusal_reason, str) and refusal_reason:
        out["refusal_reason"] = refusal_reason
    raw_conflicts = answer.get("conflicts")
    if isinstance(raw_conflicts, list) and raw_conflicts:
        rendered_conflicts = [
            {
                "a": _render_cite(conflict["a"], locate),
                "b": _render_cite(conflict["b"], locate),
                "note": conflict["note"],
            }
            for conflict in raw_conflicts
            if isinstance(conflict, dict)
            and isinstance(conflict.get("a"), dict)
            and isinstance(conflict.get("b"), dict)
            and isinstance(conflict.get("note"), str)
        ]
        if rendered_conflicts:
            out["conflicts"] = rendered_conflicts
    raw_coverage = answer.get("coverage")
    if isinstance(raw_coverage, dict) and raw_coverage:
        out["coverage"] = dict(raw_coverage)
        summary_note = raw_coverage.get("summary_note")
        if out["notice"] is None and isinstance(summary_note, str) and summary_note.strip():
            out["notice"] = summary_note.strip()
    if (
        answer.get("misconception_corrected")
        and isinstance(answer.get("correction_note"), str)
        and answer["correction_note"].strip()
    ):
        c_note = answer["correction_note"].strip()
        out["notice"] = c_note if out["notice"] is None else f"{c_note} {out['notice']}"
    return out


def mask_revoked(rendered: dict, allowed_source_ids) -> dict:
    """Hide quotes and locations from sources the reader can no longer access.

    Claim text written in the conversation itself is kept; whether it should
    also be hidden is an open product decision (architecture §4.5).
    """
    allowed = set(allowed_source_ids)
    out = {**rendered, "claims": []}
    any_masked = False
    for claim in rendered["claims"]:
        citations = []
        for cite in claim["citations"]:
            if cite.get("masked"):
                any_masked = True
                citations.append(cite)
            elif cite.get("source_id") in allowed:
                citations.append(cite)
            else:
                any_masked = True
                citations.append({"masked": True, "reason": "source_access_revoked"})
        out["claims"].append({**claim, "citations": citations})
    if any_masked:
        out.pop("check_question", None)
        out["claims"] = [c for c in out["claims"] if c.get("label") != CHECK_QUESTION_LABEL]
    if isinstance(rendered.get("conflicts"), list):
        masked_conflicts: list[dict] = []
        for conflict in rendered["conflicts"]:
            if not isinstance(conflict, dict):
                continue
            a = conflict.get("a")
            b = conflict.get("b")
            a_masked = not isinstance(a, dict) or bool(a.get("masked")) or a.get("source_id") not in allowed
            b_masked = not isinstance(b, dict) or bool(b.get("masked")) or b.get("source_id") not in allowed
            out_a = {"masked": True, "reason": "source_access_revoked"} if a_masked else a
            out_b = {"masked": True, "reason": "source_access_revoked"} if b_masked else b
            note = (
                "[Nội dung đối chiếu bị ẩn do tài liệu nguồn đã bị thu hồi quyền truy cập]"
                if (a_masked or b_masked)
                else conflict.get("note", "")
            )
            masked_conflicts.append({"a": out_a, "b": out_b, "note": note})
        out["conflicts"] = masked_conflicts
    return out
