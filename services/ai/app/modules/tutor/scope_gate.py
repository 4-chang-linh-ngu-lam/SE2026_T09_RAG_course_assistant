"""LLM-driven scope router and semantic relevance gate for Tutor (zero rule/regex lists).

Prevents over-grounding when an open course document merely mentions a keyword in passing
(e.g., an Integral Calculus textbook mentioning "Oxyz" inside a volume-integral formula)
or when a student asks to switch scope in a follow-up turn.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Literal

AnswerMode = Literal["doc_grounded", "hybrid", "general_knowledge"]

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", re.IGNORECASE)

_SCOPE_ROUTER_SYSTEM = (
    "Bạn là bộ định tuyến phạm vi cho gia sư AI trong lớp học.\n"
    "Cho: lịch sử ngắn gần nhất, câu hỏi hiện tại của học sinh, và tên tài liệu đang mở.\n"
    "Hãy quyết định xem câu hỏi hiện tại nên dùng tài liệu đang mở hay trả lời từ kiến thức nền chuẩn:\n"
    "- `doc_grounded`: học sinh hỏi trực tiếp nội dung, trang, ví dụ hoặc bài tập trong tài liệu đang mở.\n"
    "- `hybrid`: câu hỏi chung về kiến thức có thể có trong tài liệu, nên thử tra tài liệu trước.\n"
    "- `general_knowledge`: học sinh chủ động yêu cầu tách khỏi tài liệu / loại bỏ chủ đề tài liệu vừa trích "
    "(vd: hỏi khái niệm thuần, hỏi rộng hơn, bác bỏ phần vừa trả lời vì lạc đề), HOẶC tên tài liệu rõ ràng "
    "không dạy chuyên đề học sinh đang hỏi.\n"
    "Trả về DUY NHẤT 1 khối JSON bọc trong ```json ... ```:\n"
    '{"answer_mode": "doc_grounded|hybrid|general_knowledge", '
    '"use_course_docs": true/false, '
    '"excluded_topics": ["..."], '
    '"clean_query": "..."}'
)

_RELEVANCE_GATE_SYSTEM = (
    "Bạn là bộ lọc độ liên quan ngữ nghĩa cho hệ thống RAG gia sư.\n"
    "Nhiệm vụ: đánh giá từng đoạn trích tài liệu xem nó có **TRỰC TIẾP định nghĩa, giải thích hoặc "
    "hướng dẫn** câu hỏi của học sinh hay KHÔNG.\n"
    "LOẠI BỎ ngay đoạn trích nếu:\n"
    "1. Chỉ nhắc thoáng qua từ khóa trong một chủ đề/công thức khác (vd: nhắc chữ Oxyz trong bài tích phân thể tích).\n"
    "2. Trọng tâm của đoạn trích nằm trong danh sách `excluded_topics` mà học sinh không muốn.\n"
    "Trả về DUY NHẤT 1 khối JSON bọc trong ```json ... ```:\n"
    '{"keep_indices": [1, 3], "reason": "ngắn gọn 1 câu"}'
)


@dataclass(frozen=True)
class ScopeDecision:
    use_course_docs: bool = True
    answer_mode: AnswerMode = "hybrid"
    excluded_topics: tuple[str, ...] = ()
    clean_query: str = ""


def _parse_json(raw: str) -> dict[str, Any] | None:
    if not raw or not isinstance(raw, str):
        return None
    m = _JSON_BLOCK_RE.search(raw)
    candidate = m.group(1) if m else raw.strip()
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        parsed = json.loads(candidate[start : end + 1])
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _call_router_llm(generator: Any, system_prompt: str, user_prompt: str, timeout_s: float) -> str:
    fn = getattr(generator, "generate_text", None)
    if not callable(fn):
        return ""
    return fn(
        [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        max_new_tokens=256,
        temperature=0.0,
        timeout=timeout_s,
        enable_thinking=False,
    )


def _format_recent_history(history: list[Any] | tuple[Any, ...] | None, limit: int = 4) -> str:
    if not history:
        return "(Chưa có lịch sử)"
    lines: list[str] = []
    for msg in history[-limit:]:
        role = getattr(msg, "role", None) or (msg.get("role") if isinstance(msg, dict) else "user")
        text = (
            getattr(msg, "content", None)
            or getattr(msg, "text", None)
            or (msg.get("content") or msg.get("text") if isinstance(msg, dict) else "")
        )
        text_s = str(text or "").strip().replace("\n", " ")[:240]
        if text_s:
            lines.append(f"- {str(role).upper()}: {text_s}")
    return "\n".join(lines) or "(Chưa có lịch sử)"


def route_turn_scope(
    question: str,
    history: list[Any] | tuple[Any, ...] | None,
    doc_titles: list[str] | tuple[str, ...] | None,
    *,
    generator: Any,
    timeout_s: float = 12.0,
) -> ScopeDecision:
    """Decide whether this turn should query course docs or answer from general knowledge."""
    clean_q = (question or "").strip()
    if not clean_q or generator is None or not callable(getattr(generator, "generate_text", None)):
        return ScopeDecision(clean_query=clean_q)
    titles_str = ", ".join(t.strip() for t in (doc_titles or ()) if t and t.strip()) or "(Không rõ)"
    user_prompt = (
        f"[TÀI LIỆU ĐANG MỞ]: {titles_str}\n\n"
        f"[LỊCH SỬ GẦN NHẤT]:\n{_format_recent_history(history)}\n\n"
        f"[CÂU HỎI HIỆN TẠI]: {clean_q}"
    )
    try:
        raw = _call_router_llm(generator, _SCOPE_ROUTER_SYSTEM, user_prompt, timeout_s)
    except Exception:  # noqa: BLE001
        return ScopeDecision(clean_query=clean_q)
    obj = _parse_json(raw)
    if not obj:
        return ScopeDecision(clean_query=clean_q)

    raw_mode = str(obj.get("answer_mode") or "hybrid").strip().lower()
    if raw_mode not in {"doc_grounded", "hybrid", "general_knowledge"}:
        raw_mode = "hybrid"
    use_docs = obj.get("use_course_docs")
    if not isinstance(use_docs, bool):
        use_docs = raw_mode != "general_knowledge"
    if raw_mode == "general_knowledge":
        use_docs = False
    raw_excl = obj.get("excluded_topics")
    excl = (
        tuple(str(x).strip() for x in raw_excl if str(x).strip())[:6]
        if isinstance(raw_excl, list)
        else ()
    )
    rewritten = str(obj.get("clean_query") or "").strip() or clean_q
    return ScopeDecision(
        use_course_docs=use_docs,
        answer_mode=raw_mode,  # type: ignore[arg-type]
        excluded_topics=excl,
        clean_query=rewritten,
    )


def filter_relevant_evidence(
    question: str,
    excluded_topics: tuple[str, ...],
    evidence: list[dict[str, Any]],
    *,
    generator: Any,
    max_chunks: int = 6,
    timeout_s: float = 15.0,
) -> list[dict[str, Any]]:
    """Keep only retrieved chunks that directly teach/answer *question* and avoid *excluded_topics*."""
    if not evidence or generator is None or not callable(getattr(generator, "generate_text", None)):
        return evidence
    subset = evidence[:max_chunks]
    blocks: list[str] = []
    for idx, chunk in enumerate(subset, start=1):
        txt = str(
            chunk.get("text")
            or chunk.get("content")
            or chunk.get("snippet")
            or ""
        ).strip().replace("\n", " ")[:420]
        blocks.append(f"[{idx}] {txt}")
    excl_str = ", ".join(excluded_topics) if excluded_topics else "(Không có)"
    user_prompt = (
        f"[CÂU HỎI]: {question.strip()}\n"
        f"[CHỦ ĐỀ HỌC SINH MUỐN LOẠI TRỪ]: {excl_str}\n\n"
        f"[CÁC ĐOẠN TRÍCH]:\n" + "\n".join(blocks)
    )
    try:
        raw = _call_router_llm(generator, _RELEVANCE_GATE_SYSTEM, user_prompt, timeout_s)
    except Exception:  # noqa: BLE001
        return evidence
    obj = _parse_json(raw)
    if not obj or not isinstance(obj.get("keep_indices"), list):
        return evidence
    kept: list[dict[str, Any]] = []
    seen: set[int] = set()
    for raw_i in obj["keep_indices"]:
        try:
            i = int(raw_i)
        except (TypeError, ValueError):
            continue
        if 1 <= i <= len(subset) and i not in seen:
            seen.add(i)
            kept.append(subset[i - 1])
    return kept
