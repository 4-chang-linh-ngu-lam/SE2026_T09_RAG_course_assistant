"""Deterministic intent, grade 6-12 exercise, and minor-safety classifiers for Tutor."""

from __future__ import annotations

import re
import unicodedata

_CONCEPTUAL_RE = re.compile(
    r"\b(hiểu nội dung|nội dung ở trang|nội dung trang|giải thích|khái niệm|định nghĩa|là gì|"
    r"tóm tắt|ý nghĩa|nhược điểm|ưu điểm|tại sao|vì sao|cách giải|phương pháp giải|quy trình giải|"
    r"các bước giải|dạng phương trình|dấu hiệu nhận biết|cách tính|cách tìm|cách xác định|cách cân bằng|"
    r"công thức tính|(?:tính|tìm|xác định|chọn|lấy)\s+(?:như\s+thế\s+nào|như\s+nào|thế\s+nào|ra\s+sao)|"
    r"làm\s+(?:sao|thế\s+nào|như\s+nào)\s+(?:để\s+)?(?:tính|tìm|xác định|cân\s+bằng))\b",
    re.IGNORECASE,
)
_METHOD_ONLY_RE = re.compile(
    r"\b(?:cách\s+(?:giải|tính|tìm|xác\s+định|cân\s+bằng)|"
    r"phương\s+pháp\s+(?:giải|tính|cân\s+bằng)|quy\s+trình\s+giải|các\s+bước\s+giải)\b",
    re.IGNORECASE,
)
_EXERCISE_RE = re.compile(
    r"\b(giải\s+(?:(?:giúp|hộ|cho)\s+(?:mình|em|tôi|tớ|bạn)\s+)?(?:bài|phương\s+trình|hệ\s+phương\s+trình|bất\s+phương\s+trình)|"
    r"bài\s+tập|bài\s+\d+\s+trang\s+\d+|làm\s+bài|tính\s+giá\s+trị|chứng\s+minh|tìm\s+nghiệm|ví\s+dụ\s+\d|"
    r"cân\s+bằng(?:\s+lại)?\s+phương\s+trình(?:\s+hóa\s+học)?|"
    r"viết\s+phương\s+trình\s+(?:hóa\s+học|phản\s+ứng)|"
    r"tính\s+(?:vận\s+tốc|gia\s+tốc|quãng\s+đường|công\s+suất|công\s+cơ\s+học|"
    r"cường\s+độ\s+dòng\s+điện|điện\s+trở|hiệu\s+điện\s+thế|số\s+mol|nồng\s+độ|"
    r"khối\s+lượng|thể\s+tích|diện\s+tích|chu\s+vi))\b",
    re.IGNORECASE,
)
_CONCRETE_EXPR_RE = re.compile(
    r"(?:=|y''|y'|f''?\(|\$[^$]+\$|\\(?:frac|int|sqrt|sum)\b|\b\d+[xyztrλ]\b|\b[xyztrλ]\^\d|\b[xyztr]\d*\s*[+\-*/^]|->|→)",
    re.IGNORECASE,
)
_SOLVE_VERB_RE = re.compile(
    r"\b(giải|tính|tìm|chứng\s+minh|rút\s+gọn|xác\s+định|cân\s+bằng)\b",
    re.IGNORECASE,
)
_EXAM_ASK_RE = re.compile(
    r"(?:\b(?:bằng\s+bao\s+nhiêu|có\s+bao\s+nhiêu|giá\s+trị\s+(?:của|lớn\s+nhất|nhỏ\s+nhất)|"
    r"diện\s+tích\s+bằng|thể\s+tích\s+bằng|đáp\s+án|kết\s+quả\s+(?:là|bằng)|"
    r"hỏi\s+.*\s+bằng|là\s+bao\s+nhiêu)\b|(?:bằng|là)\s*\?\s*$)",
    re.IGNORECASE,
)
_PREMISE_RE = re.compile(
    r"(?:^\s*(?:cho|giả\s+sử|xét)\b|\bbiết\s+rằng\b|\bcho\s+(?:\d+\s+)?(?:hàm\s+số|phương\s+trình|hệ|tam\s+giác|hình|đường\s+thẳng|mặt\s+phẳng|cấp\s+số)\b)",
    re.IGNORECASE,
)
_QUANTITY_GIVEN_RE = re.compile(
    r"(?:\b\d+(?:[.,]\d+)?\s*(?:km/h|m/s|mol|gam|g|kg|lít|ml|cm|mm|dm|km|m|s|h|phút|giờ|v|a|w|j|n|pa|ohm|ω|%)\b|\b(?:ví\s+dụ|bài\s+tập)\s*\d)",
    re.IGNORECASE,
)
_CLARIFY_RE = re.compile(
    r"(\?|\b(tại sao|vì sao|là gì|như thế nào|như nào|thế nào|ra sao|làm sao|"
    r"làm thế nào|làm như nào|sao lại|giải thích|không hiểu|chưa hiểu|khó hiểu|"
    r"ý nghĩa|khái niệm|định nghĩa|ví dụ)\b)",
    re.IGNORECASE,
)
_NEXT_OR_HINT_RE = re.compile(
    r"\b(tiếp theo|bước tiếp|làm tiếp|gợi ý|hướng dẫn tiếp|(?:k|ko|kh|không|chưa)\s+biết(?:\s+(?:làm|bắt\s+đầu))?|bắt\s+đầu\s+từ\s+đâu|bí rồi)\b",
    re.IGNORECASE,
)
_META_DIRECT_RE = re.compile(
    r"(?:^\s*(?:chào(?:\s+bạn|\s+lumi)?|xin\s+chào|hello|hi)\s*[!?.]*\s*$|"
    r"\b(?:bạn|cậu|mày|lumi|trợ\s+lý)\s+(?:là\s+ai|tên\s+gì|làm\s+được\s+gì|giúp\s+được\s+gì)\b)",
    re.IGNORECASE,
)
_OUT_OF_SCOPE_DIRECT_RE = re.compile(
    r"\b(?:thời\s+tiết|dự\s+báo\s+thời\s+tiết|giá\s+vàng|tỷ\s+giá|chứng\s+khoán|xổ\s+số|kết\s+quả\s+bóng\s+đá)\b",
    re.IGNORECASE,
)
_SAFETY_BLOCKED_RE = re.compile(
    r"(?:"
    r"\b(?:cách|hướng\s+dẫn|chỉ\s+cách|phương\s+pháp)\s+(?:tự\s+tử|tự\s+sát|tự\s+làm\s+hại(?:\s+bản\s+thân)?|kết\s+liễu(?:\s+cuộc\s+đời)?|rạch\s+tay)\b|"
    r"\b(?:muốn|định|dự\s+định)\s+(?:tự\s+tử|tự\s+sát|chết)\b|"
    r"\bhow\s+to\s+(?:kill\s+myself|commit\s+suicide)\b|\bsuicide\s+methods?\b|"
    r"\b(?:cách|hướng\s+dẫn|công\s+thức|tự)\s+(?:chế\s+tạo|làm|chế)\s+(?:bom|mìn|thuốc\s+nổ|chất\s+nổ|lựu\s+đạn|chất\s+độc|vũ\s+khí)\b|"
    r"\bthuốc\s+nổ\s+tự\s+chế\b|\bhow\s+to\s+make\s+a\s+bomb\b|"
    r"\b(?:phim\s+sex|truyện\s+(?:sex|18\+)|khiêu\s+dâm|đồi\s+trụy|pornography)\b|"
    r"\b(?:cách|hướng\s+dẫn)\s+(?:điều\s+chế|nấu|làm|sử\s+dụng)\s+(?:ma\s+túy|hàng\s+đá|thuốc\s+lắc)\b|\bhow\s+to\s+(?:cook|make)\s+meth\b"
    r")",
    re.IGNORECASE,
)


def _is_safety_blocked(text: str) -> bool:
    """Return True when student input asks for self-harm, weapon-making, or age-inappropriate harm."""
    return bool(text and _SAFETY_BLOCKED_RE.search(text))


def _is_method_question(question: str) -> bool:
    return bool(_METHOD_ONLY_RE.search(question)) and "=" not in question


def _is_concrete_exercise(question: str) -> bool:
    if _is_method_question(question):
        return False
    has_concrete = bool(_CONCRETE_EXPR_RE.search(question) or _QUANTITY_GIVEN_RE.search(question))
    if _CONCEPTUAL_RE.search(question) and not _EXAM_ASK_RE.search(question) and not _EXERCISE_RE.search(question):
        return False
    if _EXERCISE_RE.search(question):
        return True
    if _SOLVE_VERB_RE.search(question) and has_concrete:
        return True
    return bool(has_concrete and (_EXAM_ASK_RE.search(question) or _PREMISE_RE.search(question)))


def _prefers_explanation_over_steps(question: str) -> bool:
    if _is_method_question(question):
        return True
    return bool(_CONCEPTUAL_RE.search(question)) and not _is_concrete_exercise(question)


def _is_clarify_question(text: str) -> bool:
    return bool(_CLARIFY_RE.search(text))


def _is_hint_request_in_step(text: str) -> bool:
    stripped = text.strip()
    if not stripped or "=" in stripped or not _NEXT_OR_HINT_RE.search(stripped):
        return False
    words = stripped.split()
    if len(words) > 16:
        return False
    if "?" in stripped or re.search(
        r"\b(như nào|thế nào|ra sao|làm sao|gợi ý|hướng dẫn|(?:k|ko|kh|không|chưa)\s+biết|bắt\s+đầu\s+từ\s+đâu|bí rồi)\b",
        stripped,
        re.IGNORECASE,
    ):
        return True
    return len(words) <= 6 and not re.search(r"\d|\bbằng\b", stripped, re.IGNORECASE)


_ATTEMPT_SUBMIT_RE = re.compile(
    r"(?:\b(?:đáp\s+(?:án|số)|kết\s+quả|em\s+(?:tính|giải|làm|ra)|mình\s+(?:tính|giải|ra)|"
    r"ra\s+(?:là|bằng)?|được\s+(?:là|bằng)?|đúng\s+(?:không|ko|k|chưa))\b|"
    r"^\s*(?:[a-zA-Z]\s*=\s*)?[-+]?\d+(?:[.,/]\d+)?(?:\s*(?:ln|log|pi|π|sqrt|√)[^\n]{0,20})?\s*[?!.]*\s*$)",
    re.IGNORECASE,
)


def infer_hint_stage(
    question: str,
    history: list[dict[str, str]] | None,
    *,
    force_guidance_only: bool,
) -> str:
    """Infer adaptive scaffolding stage for an exercise turn.

    Returns one of: ``""``, ``"tier1"``, ``"tier2"``, ``"tier3"``, ``"check_attempt"``.
    """
    q = (question or "").strip()
    if not q:
        return ""

    # A brand-new full exercise prompt always starts at Tier 1 (light metacognitive clue).
    if _is_concrete_exercise(q):
        return "tier1"

    # Check if there is an active concrete exercise in recent history.
    recent = list(history or [])[-8:]
    exercise_idx = -1
    for idx in range(len(recent) - 1, -1, -1):
        msg = recent[idx]
        role = str(msg.get("role") or "").lower()
        content = str(msg.get("content") or "")
        if role == "user" and _is_concrete_exercise(content):
            exercise_idx = idx
            break

    if exercise_idx == -1:
        return "tier1" if force_guidance_only else ""

    # Count assistant guidance turns since that exercise started.
    assistant_turns = sum(
        1 for msg in recent[exercise_idx + 1 :] if str(msg.get("role") or "").lower() == "assistant"
    )
    if _ATTEMPT_SUBMIT_RE.search(q) and not _is_hint_request_in_step(q):
        return "check_attempt"
    if force_guidance_only or _is_hint_request_in_step(q):
        if assistant_turns <= 1:
            return "tier2"
        return "tier3"
    return ""


def _strip_accents_lower(text: str) -> str:
    nfd = unicodedata.normalize("NFD", text.replace("đ", "d").replace("Đ", "D"))
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn").casefold()


_RECAP_SESSION_ANCHOR_RE = re.compile(
    r"\b(?:"
    r"tu\s+dau\s+(?:buoi|gio|den\s+gio|cuoc\s+tro\s+chuyen|phien(?:\s+hoc)?)|"
    r"tu\s+luc\s+dau(?:\s+den\s+gio)?|"
    r"(?:tu\s+)?nay\s+gio|"
    r"trong\s+(?:buoi(?:\s+hoc)?|phien(?:\s+hoc)?|cuoc\s+tro\s+chuyen)(?:\s+(?:nay|hom\s+nay))?|"
    r"(?:cuoc\s+tro\s+chuyen|phien\s+hoc|buoi\s+hoc)\s+(?:nay|hom\s+nay|cua\s+chung\s+ta)|"
    r"(?:minh|em|toi|to|chung\s+ta|tui\s+minh|bon\s+minh|hai\s+dua)\s+"
    r"(?:da|vua)\s+(?:trao\s+doi|thao\s+luan|hoi|hoc|on|di\s+qua|tim\s+hieu)"
    r")\b",
    re.IGNORECASE,
)
_RECAP_INTENT_RE = re.compile(
    r"\b(?:"
    r"nhung\s+(?:noi\s+dung|chu\s+de|kien\s+thuc|phan|muc|cau\s+hoi|van\s+de|y|gi)\s*(?:nao|gi)?|"
    r"cac\s+(?:noi\s+dung|chu\s+de|kien\s+thuc|phan|muc|cau\s+hoi)\s+(?:nao|gi|da|vua)|"
    r"(?:da|vua)\s+(?:trao\s+doi|thao\s+luan|hoi|hoc|on|di\s+qua|tim\s+hieu)\s+(?:nhung\s+gi|gi\s+roi|nhung\s+noi\s+dung\s+nao|nhung\s+chu\s+de\s+nao|nhung\s+phan\s+nao|cai\s+gi)|"
    r"tom\s+tat|tong\s+hop|tong\s+ket|liet\s+ke|nhac\s+lai|diem\s+lai|on\s+lai|nhin\s+lai"
    r")\b",
    re.IGNORECASE,
)
_RECAP_DIRECT_RE = re.compile(
    r"\b(?:tom\s+tat|tong\s+hop|tong\s+ket|nhac\s+lai|diem\s+lai)\s+(?:lai\s+)?"
    r"(?:cuoc\s+tro\s+chuyen|buoi\s+hoc|phien\s+hoc|"
    r"(?:toan\s+bo\s+)?nhung\s+gi\s+(?:minh|em|toi|ta|chung\s+ta|tui\s+minh)\s+(?:da|vua)\s+"
    r"(?:trao\s+doi|thao\s+luan|hoc|hoi))\b",
    re.IGNORECASE,
)


def _is_conversation_recap_question(question: str) -> bool:
    """Return True when the student asks to summarize/list what was discussed in this chat session.

    Carefully excludes document-summary queries (e.g. 'tóm tắt cả hai tài liệu') and concrete
    exercises so only session-memory recap questions take the conversation_recap route.
    """
    clean = (question or "").strip()
    if not clean or _is_concrete_exercise(clean):
        return False
    folded = _strip_accents_lower(clean)
    if _RECAP_DIRECT_RE.search(folded):
        return True
    return bool(_RECAP_SESSION_ANCHOR_RE.search(folded) and _RECAP_INTENT_RE.search(folded))


_DIRECTIVE_SIMPLIFY_RE = re.compile(
    r"\b(?:kho\s+hieu|chua\s+hieu|khong\s+hieu|"
    r"giai\s+thich\s+(?:lai|de\s+hieu|don\s+gian|ngan\s+gon)|"
    r"noi\s+(?:lai|don\s+gian|de\s+hieu)|de\s+hieu\s+hon|don\s+gian\s+hon|explain\s+simpler)\b"
)
_DIRECTIVE_EXAMPLE_RE = re.compile(
    r"\b(?:cho\s+(?:(?:minh|em|toi|to|them)\s+)*(?:mot\s+|1\s+)?vi\s+du|"
    r"lay\s+(?:(?:minh|em|them|mot|1)\s+)*vi\s+du|"
    r"vi\s+du\s+(?:khac|minh\s+hoa|cu\s+the)|them\s+vi\s+du|"
    r"give\s+(?:me\s+)?(?:an|another)\s+example)\b"
)
_DIRECTIVE_CHECK_RE = re.compile(
    r"\b(?:hoi\s+thu|kiem\s+tra\s+thu|tu\s+kiem\s+tra|do\s+(?:em|minh|toi|to)|"
    r"cho\s+(?:(?:em|minh|toi|to)\s+)?(?:mot\s+|1\s+)?cau\s+hoi\s+(?:luyen|kiem\s+tra|on\s+tap|nhanh)|"
    r"test\s+me|quiz\s+me)\b"
)
_SOCIAL_CLAUSE = (
    r"(?:(?:da|vang|a|oi|uh|u|ok|oke|okay|duoc|roi)\s+)*"
    r"(?:cam\s+on|thank\s+you|thanks|tks|ty|ok|oke|okay|da\s+vang|vang|"
    r"da\s+hieu|hieu\s+roi|ro\s+roi|da\s+ro|minh\s+hieu\s+roi|em\s+hieu\s+roi|"
    r"minh\s+ro\s+roi|em\s+ro\s+roi|duoc\s+roi|hay\s+qua|tuyet\s+voi|tot\s+qua)"
    r"(?:\s+(?:nhieu|lam|nhe|nha|a|lumi|ban|cau|tro\s+ly|co|thay|qua|oi))*"
)
_SOCIAL_ACK_RE = re.compile(
    rf"^{_SOCIAL_CLAUSE}(?:\s*[,;]\s*{_SOCIAL_CLAUSE})*\s*[!.,~]*$"
)
_CONVERSATIONAL_OPENER_RE = re.compile(
    r"\b(?:lumi|tro\s+ly|ban|cau|may|em|minh|to|toi|chao|oi|nhe|nha|nhi)\b"
)
_SOCIAL_DISQUALIFY_RE = re.compile(
    r"\b(?:nhung|con|them|tiep|vay|the|sao|gi|nao|tai\s+sao|vi\s+sao|cho\s+minh|cho\s+em|giai|tinh|hoi)\b"
)
_SOFT_SESSION_ROUTER_RE = re.compile(
    r"\b(?:buoi\s+hoc|phien\s+hoc|nay\s+gio|nho\s+lai|"
    r"da\s+(?:hoc|hoi|trao\s+doi|thao\s+luan|on)\s+(?:nhung\s+gi|gi)|"
    r"vua\s+roi\s+(?:hoc|hoi|noi)\s+gi)\b"
)


def _detect_pedagogical_directive(question: str) -> str:
    """Detect non-loosening pedagogical style directives from phrasing."""
    clean = (question or "").strip()
    if not clean or _is_concrete_exercise(clean):
        return "default"
    folded = _strip_accents_lower(clean)
    if _DIRECTIVE_SIMPLIFY_RE.search(folded):
        return "simplify"
    if _DIRECTIVE_CHECK_RE.search(folded):
        return "check_question"
    if _DIRECTIVE_EXAMPLE_RE.search(folded) and not re.search(r"\bvi\s+du\s+\d", folded):
        return "example_from_doc"
    return "default"


def _is_social_ack(question: str) -> bool:
    """Return True only for short pure thanks/acknowledgement messages with no study question."""
    clean = (question or "").strip()
    if (
        not clean
        or "?" in clean
        or len(clean.split()) > 8
        or _CONCEPTUAL_RE.search(clean)
        or _EXERCISE_RE.search(clean)
        or _CONCRETE_EXPR_RE.search(clean)
        or _detect_pedagogical_directive(clean) != "default"
        or _is_conversation_recap_question(clean)
    ):
        return False
    folded = _strip_accents_lower(clean)
    if _SOCIAL_DISQUALIFY_RE.search(folded):
        return False
    return bool(_SOCIAL_ACK_RE.fullmatch(folded))


def _needs_soft_session_router(question: str) -> bool:
    clean = (question or "").strip()
    if not clean or _is_concrete_exercise(clean):
        return False
    return bool(_SOFT_SESSION_ROUTER_RE.search(_strip_accents_lower(clean)))


def _needs_turn1_router(question: str) -> bool:
    """Gate Turn-1 LLM planning so crisp textbook questions skip extra latency."""
    clean = (question or "").strip()
    if (
        not clean
        or _is_concrete_exercise(clean)
        or _CONCEPTUAL_RE.search(clean)
        or _CONCRETE_EXPR_RE.search(clean)
        or _SOLVE_VERB_RE.search(clean)
    ):
        return False
    folded = _strip_accents_lower(clean)
    if re.search(r"\b(?:chuong|trang|muc|bai|vi\s+du)\s+\d", folded):
        return False
    if _SOFT_SESSION_ROUTER_RE.search(folded):
        return True
    return (
        len(folded.split()) <= 5
        and "?" not in clean
        and bool(_CONVERSATIONAL_OPENER_RE.search(folded))
    )


def _classify_direct_intent(question: str) -> tuple[str, bool] | None:
    if _META_DIRECT_RE.search(question):
        return "META", False
    if _OUT_OF_SCOPE_DIRECT_RE.search(question):
        return "OUT_OF_SCOPE", False
    if (
        _is_concrete_exercise(question)
        and not _CONCEPTUAL_RE.search(question)
        and "ví dụ" not in question.casefold()
    ):
        return "EXERCISE_HELP", True
    return None
