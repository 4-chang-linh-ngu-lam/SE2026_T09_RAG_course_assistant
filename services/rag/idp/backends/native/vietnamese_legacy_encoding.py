"""Deterministic TCVN3 (ABC) and VNI legacy Vietnamese font decoding to Unicode NFC.

Many Vietnamese textbooks and exam PDFs produced with older typesetting tools
embed `.Vn*` (TCVN3) or `VNI-*` fonts whose glyph codepoints map onto Latin-1
punctuation/extended characters (e.g. `§Þnh lÝ` -> `Định lí`, `®ång biÕn` ->
`đồng biến`, `®−îc` -> `được`).

Decoding these deterministically at extraction and canonical-projection time
prevents garbled text from blinding lexical/dense retrieval or triggering false
OCR-quality review holds.
"""
from __future__ import annotations

import re
import unicodedata

# Font-name patterns (case-insensitive). Matches subset prefixes like `ABCDEF+.VnTime`.
_TCVN3_FONT_RE = re.compile(
    r"(?:^|[+\-_.\s])(?:\.?vn(?:time|arial|helvet|avant|book|courier|universe|vogue|bahamas|century|cooper|free|lincoln|mystical|present|revue|southern|stamp|technical|teke)|tcvn3?|abc[-_]?vn)",
    re.IGNORECASE,
)
_VNI_FONT_RE = re.compile(r"(?:^|[+\-_.\s])vni[-_\s]", re.IGNORECASE)

# Standard TCVN3 (ABC) single-codepoint mapping table.
# Note: PyMuPDF often maps TCVN3 0xAD (soft hyphen -> `ư`) to U+2212 (`−`) or U+00AD.
_TCVN3_MAP: dict[str, str] = {
    "\u00a1": "Ă",  # ¡
    "\u00a2": "Â",  # ¢
    "\u00a3": "Ê",  # £
    "\u00a4": "Ô",  # ¤
    "\u00a5": "Ơ",  # ¥
    "\u00a6": "Ư",  # ¦
    "\u00a7": "Đ",  # §
    "\u00a8": "ă",  # ¨
    "\u00a9": "â",  # ©
    "\u00aa": "ê",  # ª
    "\u00ab": "ô",  # «
    "\u00ac": "ơ",  # ¬
    "\u00ad": "ư",  # soft hyphen
    "\u00ae": "đ",  # ®
    "\u00b5": "à",  # µ
    "\u00b6": "ả",  # ¶
    "\u00b7": "ã",  # ·
    "\u00b8": "á",  # ¸
    "\u00b9": "ạ",  # ¹
    "\u00bb": "ằ",  # »
    "\u00bc": "ẳ",  # ¼
    "\u00bd": "ẵ",  # ½
    "\u00be": "ắ",  # ¾
    "\u00c6": "ặ",  # Æ
    "\u00c7": "ầ",  # Ç
    "\u00c8": "ẩ",  # È
    "\u00c9": "ẫ",  # É
    "\u00ca": "ấ",  # Ê
    "\u00cb": "ậ",  # Ë
    "\u00cc": "è",  # Ì
    "\u00ce": "ẻ",  # Î
    "\u00cf": "ẽ",  # Ï
    "\u00d0": "é",  # Ð
    "\u00d1": "ẹ",  # Ñ
    "\u00d2": "ề",  # Ò
    "\u00d3": "ể",  # Ó
    "\u00d4": "ễ",  # Ô
    "\u00d5": "ế",  # Õ
    "\u00d6": "ệ",  # Ö
    "\u00d7": "ì",  # ×
    "\u00d8": "ỉ",  # Ø
    "\u00dc": "ĩ",  # Ü
    "\u00dd": "í",  # Ý
    "\u00de": "ị",  # Þ
    "\u00df": "ò",  # ß
    "\u00e1": "ỏ",  # á
    "\u00e2": "õ",  # â
    "\u00e3": "ó",  # ã
    "\u00e4": "ọ",  # ä
    "\u00e5": "ồ",  # å
    "\u00e6": "ổ",  # æ
    "\u00e7": "ỗ",  # ç
    "\u00e8": "ố",  # è
    "\u00e9": "ộ",  # é
    "\u00ea": "ờ",  # ê
    "\u00eb": "ở",  # ë
    "\u00ec": "ỡ",  # ì
    "\u00ed": "ớ",  # í
    "\u00ee": "ợ",  # î
    "\u00ef": "ù",  # ï
    "\u00f1": "ủ",  # ñ
    "\u00f2": "ũ",  # ò
    "\u00f3": "ú",  # ó
    "\u00f4": "ụ",  # ô
    "\u00f5": "ừ",  # õ
    "\u00f6": "ử",  # ö
    "\u00f7": "ữ",  # ÷
    "\u00f8": "ứ",  # ø
    "\u00f9": "ự",  # ù
    "\u00fa": "ỳ",  # ú
    "\u00fb": "ỷ",  # û
    "\u00fc": "ỹ",  # ü
    "\u00fd": "ý",  # ý
    "\u00fe": "ỵ",  # þ
}

_TCVN3_TRANS = str.maketrans(_TCVN3_MAP)

# Characters that NEVER appear inside legitimate Unicode Vietnamese prose words,
# only in TCVN3-encoded text (e.g. §Þnh, ®ång, hµm, gi¶, kho¶ng, biÕn, trªn, ®−îc).
_TCVN3_SIGNATURE_RE = re.compile(
    r"(?:[A-Za-z][µ¶·¸¹»¼½¾ÆÇÈÉÊËÌÎÏÐÑÒÓÔÕÖ×ØÜÞßäåæçëîïñö÷øùûüþ¨©ª«¬®§]"
    r"|[§®¨©ª«¬¡¢£¤¥¦ÞÐÑÒÓÔÕÖØÜßäåæçëîïñö÷øùûüþ][A-Za-zµ¶·¸¹»¼½¾ÆÇÈÉÊËÌÎÏÐÑÒÓÔÕÖ×ØÜÞßäåæçëîïñö÷øùûüþ])"
)
# Distinctly Unicode-only Vietnamese letters (above U+00FF) — if a string already
# contains these, it is already Unicode Vietnamese, NOT TCVN3.
_UNICODE_VI_RE = re.compile(r"[\u0102\u0103\u0110\u0111\u0128\u0129\u0168\u0169\u01a0\u01a1\u01af\u01b0\u1ea0-\u1ef9]")

# In TCVN3 PDFs extracted by PyMuPDF, 0xAD (`ư`) frequently appears as U+2212 (`−`)
# adjacent to Vietnamese letters (e.g. `®−îc` -> `được`, `ng−êi` -> `người`, `nh−` -> `như`).
_TCVN3_MINUS_AS_U_HORN_RE = re.compile(
    r"(?<=[A-Za-z®§])\u2212(?=[A-Za-zµ¶·¸¹»¼½¾ÆÇÈÉÊËÌÎÏÐÑÒÓÔÕÖ×ØÜÞßäåæçëîïñö÷øùûüþª«¬¨©\s.,;:!?)]|$)"
)


def is_tcvn3_font(font_name: str | None) -> bool:
    return bool(font_name and _TCVN3_FONT_RE.search(font_name))


def is_vni_font(font_name: str | None) -> bool:
    return bool(font_name and _VNI_FONT_RE.search(font_name))


def looks_like_tcvn3(text: str) -> bool:
    """Return True if *text* is unmistakably TCVN3-encoded Vietnamese prose."""
    if not text or len(text) < 4:
        return False
    if _UNICODE_VI_RE.search(text):
        return False
    hits = _TCVN3_SIGNATURE_RE.findall(text)
    # Require >= 2 TCVN3 word-internal signature hits (or 1 on very short titles like `§Þnh lÝ`)
    if len(hits) >= 2:
        return True
    if len(hits) == 1 and len(text.strip()) <= 24 and any(ch in text for ch in "§®Þµ¶¸¹ª«¬ÕÊ"):
        return True
    return False


def decode_tcvn3(text: str) -> str:
    """Convert a TCVN3-encoded string to Unicode NFC."""
    if not text:
        return text
    # Convert U+2212 (`−`) used for 0xAD (`ư`) inside TCVN3 words before translating.
    prepared = _TCVN3_MINUS_AS_U_HORN_RE.sub("ư", text)
    return unicodedata.normalize("NFC", prepared.translate(_TCVN3_TRANS))


def decode_legacy_vietnamese_span(text: str, font_name: str | None = None) -> str:
    """Decode TCVN3 (by font name or signature) to Unicode NFC; no-op on normal text."""
    if not text:
        return text
    if is_tcvn3_font(font_name):
        return decode_tcvn3(text)
    if looks_like_tcvn3(text):
        return decode_tcvn3(text)
    return text


def normalize_legacy_vietnamese_text(text: str) -> str:
    """Line-by-line idempotent TCVN3 -> Unicode normalization for canonical text."""
    if not text:
        return text
    lines = text.splitlines(keepends=True)
    changed = False
    out: list[str] = []
    for line in lines:
        if looks_like_tcvn3(line):
            out.append(decode_tcvn3(line))
            changed = True
        else:
            out.append(line)
    return "".join(out) if changed else text
