"""Render validated answers for display, and mask revoked sources in history.

The model only ever emits ``S{i}`` ids and exact quotes. Document names and
page/slide/section locations come from the service's ``locate`` callback, which
maps immutable source spans to the document version the class may read (C2).
History is re-checked against current grants at read time (H4).
"""
from __future__ import annotations

GENERAL_LABEL = "Kiến thức phổ thông chung (ngoài tài liệu lớp)"
COMPUTED_LABEL = "Tính toán xác minh tự động"
STATUS_NOTICE = {
    "answered": None,
    "partially_answered": "Tài liệu của lớp chỉ trả lời được một phần câu hỏi.",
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


def _render_cite(cite: dict, locate) -> dict:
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
        rendered = {"text": claim["text"], "basis": claim["basis"], "citations": []}
        if claim["basis"] == "general":
            rendered["label"] = GENERAL_LABEL
        elif claim["basis"] == "computed":
            rendered["label"] = COMPUTED_LABEL
            claims.append(rendered)
            continue
        for cite in claim.get("evidence") or ():
            rendered["citations"].append(_render_cite(cite, locate))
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
    for claim in rendered["claims"]:
        citations = []
        for cite in claim["citations"]:
            if cite.get("masked") or cite.get("source_id") in allowed:
                citations.append(cite)
            else:
                citations.append({"masked": True, "reason": "source_access_revoked"})
        out["claims"].append({**claim, "citations": citations})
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
