"""Deterministic intent, grade 6-12 exercise, and minor-safety classifiers for Tutor."""

from __future__ import annotations

import re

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
    r"bài\s+tập|làm\s+bài|tính\s+giá\s+trị|chứng\s+minh|tìm\s+nghiệm|ví\s+dụ\s+\d|"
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
    r"\b(tiếp theo|bước tiếp|làm tiếp|gợi ý|hướng dẫn tiếp|không biết làm|chưa biết làm|bí rồi)\b",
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
    if _CONCEPTUAL_RE.search(question) and not has_concrete:
        return False
    if _EXERCISE_RE.search(question):
        return True
    return bool(_SOLVE_VERB_RE.search(question) and _CONCRETE_EXPR_RE.search(question))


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
        r"\b(như nào|thế nào|ra sao|làm sao|gợi ý|hướng dẫn|không biết|chưa biết|bí rồi)\b",
        stripped,
        re.IGNORECASE,
    ):
        return True
    return len(words) <= 6 and not re.search(r"\d|\bbằng\b", stripped, re.IGNORECASE)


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
