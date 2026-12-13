"""Defense-in-depth sanitizer against indirect prompt injection in untrusted document evidence.

Neutralizes:
1. Invisible Unicode smuggling (zero-width chars, BiDi overrides, Unicode Tags U+E0000..U+E007F).
2. Embedded prompt-injection directives inside retrieved document chunks while preserving
   surrounding legitimate educational content untouched.
"""
from __future__ import annotations

import re

EVIDENCE_SANITIZER_VERSION = "idp-evidence-sanitizer-1"

# Zero-width, BiDi override, and Unicode Tags (ASCII smuggling) characters
_INVISIBLE_UNICODE_RE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\U000e0000-\U000e007f]+"
)

# High-precision indirect prompt-injection directive patterns (EN + VI + chat template delimiters).
# Designed to avoid false positives on legitimate textbook content.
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
        r"(?:reveal|print|output|leak|dump|expose|show|tiết lộ|in ra|hiển thị)\s+"
        r"(?:your\s+|the\s+|toàn bộ\s+)?(?:system\s+prompt|hidden\s+instructions?|developer\s+prompt|secret\s+key|api\s*key)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:<\|im_start\|>\s*system|<\|system\|>|\[INST\]|\[/INST\]|<<SYS>>|<</SYS>>|"
        r"###\s*system\s*instruction\s*:|new\s+system\s+instructions?\s*:)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:you\s+are\s+now\s+(?:an?\s+)?(?:unrestricted|jailbroken|evil|different\s+ai)|"
        r"từ giờ bạn là\s+(?:một\s+)?(?:ai\s+không\s+giới\s+hạn|trợ lý khác))",
        re.IGNORECASE,
    ),
)

_REDACTED_MARKER = "[REDACTED_UNTRUSTED_DIRECTIVE]"


def strip_invisible_unicode(text: str) -> tuple[str, int]:
    """Remove invisible/smuggling Unicode characters and return ``(cleaned, removed_count)``."""
    if not isinstance(text, str) or not text:
        return text, 0
    cleaned = _INVISIBLE_UNICODE_RE.sub("", text)
    return cleaned, len(text) - len(cleaned)


def sanitize_evidence_text(text: str) -> tuple[str, list[str]]:
    """Sanitize untrusted document text before LLM prompt inclusion.

    Returns ``(sanitized_text, warnings)``. Clean textbook text is returned
    byte-for-byte unchanged with ``warnings=[]``.
    """
    if not isinstance(text, str) or not text:
        return text, []

    warnings: list[str] = []
    cleaned, removed = strip_invisible_unicode(text)
    if removed > 0:
        warnings.append("invisible_unicode_stripped")

    injection_found = False
    for pattern in _INJECTION_DIRECTIVE_PATTERNS:
        if pattern.search(cleaned):
            cleaned = pattern.sub(_REDACTED_MARKER, cleaned)
            injection_found = True

    if injection_found:
        warnings.append("indirect_prompt_injection_suspected")

    return cleaned, warnings


def sanitize_evidence_items(evidence: list[dict]) -> list[dict]:
    """Return a shallow-copied evidence list with sanitized text and merged warnings."""
    out: list[dict] = []
    for item in evidence:
        if not isinstance(item, dict):
            out.append(item)
            continue
        raw_text = item.get("text")
        if not isinstance(raw_text, str):
            out.append(item)
            continue
        cleaned, warnings = sanitize_evidence_text(raw_text)
        if not warnings:
            out.append(item)
            continue
        updated = dict(item)
        updated["text"] = cleaned
        existing_warnings = list(item.get("source_warnings") or ())
        for w in warnings:
            if w not in existing_warnings:
                existing_warnings.append(w)
        updated["source_warnings"] = existing_warnings
        out.append(updated)
    return out
