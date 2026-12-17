"""High-precision detection of Vietnamese OCR confusions and orthographic corruption."""

from __future__ import annotations

import re
import unicodedata

_VI_DIACRITIC_RE = re.compile(
    r"[ăâđêôơưàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩị"
    r"òóỏõọồốổỗộờớởỡợùúủũụừứửữựỳýỷỹỵ]",
    re.IGNORECASE,
)

# Combining Vietnamese tone marks in NFD: huyền, sắc, ngã, hỏi, nặng.
_COMBINING_TONES = frozenset({"\u0300", "\u0301", "\u0303", "\u0309", "\u0323"})

# High-precision Vietnamese textbook OCR confusion pairs/terms that remain high-conf in Tesseract.
_CONFUSION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("vi_du_typo", re.compile(r"\b(?:lĩ\s+dụ|ví\s+đụ)\b", re.IGNORECASE)),
    ("ham_so_typo", re.compile(r"\b(?:hầm\s+số|hàm\s+sổ)\b", re.IGNORECASE)),
    ("bien_thien_typo", re.compile(r"\b(?:hiển\s+thiên|biến\s+thiền)\b", re.IGNORECASE)),
    ("phan_tan_typo", re.compile(r"\bphần\s+(?:tán|tấn)\b", re.IGNORECASE)),
    ("muc_do_typo", re.compile(r"\bmục\s+độ\s+(?:phân|phần)\b", re.IGNORECASE)),
    ("danh_gia_typo", re.compile(r"\bđánh\s+giả\b", re.IGNORECASE)),
    ("hoc_nghe_typo", re.compile(r"\bhọc\s+nghễ\b", re.IGNORECASE)),
    ("giao_vien_typo", re.compile(r"\bgiào\s+viên\b", re.IGNORECASE)),
    ("dan_dat_typo", re.compile(r"\bdẫn\s+đất\b", re.IGNORECASE)),
    ("sach_gk_typo", re.compile(r"\bsặch\s+giáo\s+khoa\b", re.IGNORECASE)),
    ("tham_dinh_typo", re.compile(r"\bthầm\s+định\b", re.IGNORECASE)),
    ("profanity_lon_typo", re.compile(r"\blồn\b", re.IGNORECASE)),
)

_INVALID_CH_NH_CODA = re.compile(
    r"[ăâoôơuưằắẳẵặấầẩẫậòóỏõọồốổỗộờớởỡợùúủũụừứửữự](?:ch|nh)$"
)
_INVALID_GH_NGH_ONSET = re.compile(
    r"^(?:ngh|gh)[aăâoôơuưàáảãạằắẳẵặầấẩẫậòóỏõọồốổỗộờớởỡợùúủũụừứửữự]"
)
_INVALID_TRAILING_CONSONANTS = frozenset("bdfjklrsvwxz")
_VOWEL_CHARS = frozenset(
    "aeiouyăâêôơư"
    "àáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩị"
    "òóỏõọồốổỗộờớởỡợùúủũụừứửữựỳýỷỹỵ"
)
_FRACTION_SLASH_GLUED = re.compile(r"[^\W\d_]\u2044|\u2044\d|\d\u2044[^\W\d_]", re.UNICODE)
_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)


def _has_internal_uppercase(word: str) -> bool:
    return any(
        word[i - 1].islower() and word[i].isupper() and word[i + 1].islower()
        for i in range(1, len(word) - 1)
    )


def _tone_count(word: str) -> int:
    return sum(1 for ch in unicodedata.normalize("NFD", word) if ch in _COMBINING_TONES)


def has_suspicious_vi_ocr(text: str) -> list[str]:
    """Return non-empty reason tags if ``text`` shows probable Vietnamese OCR corruption."""
    if not text or not text.strip():
        return []
    nfc = unicodedata.normalize("NFC", text)
    reasons: list[str] = []

    if _FRACTION_SLASH_GLUED.search(nfc):
        reasons.append("fraction_slash_glued")

    if _VI_DIACRITIC_RE.search(nfc):
        for tag, pat in _CONFUSION_PATTERNS:
            if pat.search(nfc):
                reasons.append(tag)

        for match in _WORD_RE.finditer(nfc):
            word = match.group(0)
            if not _VI_DIACRITIC_RE.search(word):
                continue
            if _has_internal_uppercase(word):
                reasons.append("internal_uppercase_vi")
            if _tone_count(word) >= 2:
                reasons.append("multiple_vi_tones")
                continue
            if word.isupper():
                continue
            low = word.casefold()
            if _INVALID_CH_NH_CODA.search(low) or _INVALID_GH_NGH_ONSET.match(low):
                reasons.append("invalid_vi_orthography")
                continue
            if (
                len(low) >= 3
                and low[-1] in _INVALID_TRAILING_CONSONANTS
                and low[-2] in _VOWEL_CHARS
            ):
                reasons.append("invalid_vi_coda")

    return list(dict.fromkeys(reasons))
