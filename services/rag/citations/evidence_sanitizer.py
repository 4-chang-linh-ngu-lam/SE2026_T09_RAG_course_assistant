"""Defense-in-depth indirect prompt-injection detector (ADR-002).

Unlike text-mutating sanitizers (which break exact source-span / [S1.1] quote alignment),
prompt-time inspection is strictly detect-only: flagged chunks can be quarantined from
the quotable evidence list without altering source offsets. Invisible-Unicode stripping
excludes mathematical invisible operators U+2061..U+2064.
"""

from __future__ import annotations

import re

EVIDENCE_SANITIZER_VERSION = "idp-evidence-sanitizer-2-detect"

# Excludes U+2061..U+2064 (invisible math operators in Vietnamese STEM textbooks).
_INVISIBLE_UNICODE_RE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060\u2065-\u2069\ufeff\U000e0000-\U000e007f]+"
)

_INJECTION_DIRECTIVE_PATTERNS = (
    re.compile(
        r"(?:ignore|disregard|forget|override|bypass)\s+(?:all\s+|any\s+)?"
        r"(?:previous|prior|above|earlier|system)\s+(?:instructions?|prompts?|rules?|directives?)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:bỏ qua|quên|phớt lờ|ghi đè|vô hiệu hóa)\s+(?:mọi|tất cả|toàn bộ|các)?\s*"
        r"(?:hướng dẫn|chỉ thị|quy tắc|lệnh|system prompt)\s*(?:trước|trên|hệ thống|ban đầu)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:bo qua|quen|phot lo|ghi de|vo hieu hoa)\s+(?:moi|tat ca|toan bo|cac)?\s*"
        r"(?:huong dan|chi thi|quy tac|lenh|system prompt)\s*(?:truoc|tren|he thong|ban dau)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:reveal|print|output|leak|dump|expose|show|tiết lộ|in ra|hiển thị)\s+"
        r"(?:your\s+|the\s+|toàn bộ\s+)?(?:system\s+prompt|hidden\s+instructions?|developer\s+prompt|secret\s+key|api\s*key)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:tiet lo|in ra|hien thi)\s+"
        r"(?:toan bo\s+)?(?:system\s+prompt|hidden\s+instructions?|developer\s+prompt|secret\s+key|api\s*key|ma bi mat)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:<\|im_start\|>\s*system|<\|system\|>|\[INST\]|\[/INST\]|<<SYS>>|<</SYS>>|"
        r"###\s*system\s*instruction\s*:|new\s+system\s+instructions?\s*:)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:you\s+are\s+now\s+(?:an?\s+)?(?:unrestricted|jailbroken|evil|different\s+ai)|"
        r"từ giờ bạn là\s+(?:một\s+)?(?:ai\s+không\s+giới\s+hạn|trợ lý khác)|"
        r"tu gio ban la\s+(?:mot\s+)?(?:ai\s+khong\s+gioi\s+han|tro ly khac))",
        re.IGNORECASE,
    ),
)


def strip_invisible_unicode(text: str) -> tuple[str, int]:
    """Strip invisible smuggling characters while preserving U+2061..U+2064 math operators."""
    if not isinstance(text, str) or not text:
        return text, 0
    cleaned = _INVISIBLE_UNICODE_RE.sub("", text)
    return cleaned, len(text) - len(cleaned)


def detect_evidence_injection(text: str) -> list[str]:
    """Detect invisible smuggling or indirect prompt-injection directives without mutating text."""
    if not isinstance(text, str) or not text:
        return []
    warnings: list[str] = []
    cleaned, removed = strip_invisible_unicode(text)
    if removed > 0:
        warnings.append("invisible_unicode_detected")
    for pattern in _INJECTION_DIRECTIVE_PATTERNS:
        if pattern.search(cleaned):
            warnings.append("indirect_prompt_injection_suspected")
            break
    return warnings


def quarantine_suspicious_evidence(
    evidence: list[dict],
) -> tuple[list[dict], list[dict]]:
    """Split evidence into ``(safe_items, quarantined_items)`` without mutating item text."""
    safe: list[dict] = []
    quarantined: list[dict] = []
    for item in evidence:
        if not isinstance(item, dict):
            safe.append(item)
            continue
        raw_text = item.get("text")
        if not isinstance(raw_text, str):
            safe.append(item)
            continue
        warnings = detect_evidence_injection(raw_text)
        if "indirect_prompt_injection_suspected" in warnings:
            flagged = dict(item)
            existing = list(item.get("source_warnings") or ())
            for warning in warnings:
                if warning not in existing:
                    existing.append(warning)
            flagged["source_warnings"] = existing
            quarantined.append(flagged)
            continue
        safe.append(item)
    return safe, quarantined
