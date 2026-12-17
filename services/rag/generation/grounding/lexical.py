"""Cheap lexical grounding checks: numbers and proper names (§4.4 tier 3).

A claim's numbers (digits) and mid-sentence capitalised names must occur in the
text it cites. This is a filter against invented figures, not entailment.
Number tokens are compared as *sets of readings* because "1.000" and "3,5" are
ambiguous between Vietnamese and English conventions.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Sequence

from .safe_math import MathError
from .safe_math import evaluate as _eval_math
from .safe_math import extract_numeric_candidates as _extract_numeric_candidates
from .safe_math import normalize_latex_numeric as _normalize_latex_numeric

_NUMBER = re.compile(r"(?<![\w.,])[-−]?\d+(?:[.,]\d+)*(?:\s?\\?%)?")
_WORD = re.compile(r"\w+", re.UNICODE)
_SENTENCE_START = re.compile(r"(?:^|[.!?:;\n•\-–—\"“'”«(]\s*|^\s*[-*+]\s*)$")
_LATEX_SUBSCRIPT = re.compile(r"([A-Za-zα-ωΑ-Ω])_\{([^{}]*)\}")
_LATEX_SIMPLE_SUBSCRIPT = re.compile(r"([A-Za-zα-ωΑ-Ω])_(\d+)")
_SUB_DIGIT = re.compile(r"([A-Za-zα-ωΑ-Ω])([₀-₉]+)")
_LATEX_SUPERSCRIPT = re.compile(r"([A-Za-zα-ωΑ-Ω])\^\{([^{}]*)\}")
_SUPER_DIGIT = re.compile(r"([A-Za-zα-ωΑ-Ω])([⁰¹²³⁴⁵⁶⁷⁸⁹]+)")
_VI_THOUSANDS = re.compile(r"^\d{1,3}(?:\.\d{3})+(?:,\d+)?$")
_EN_THOUSANDS = re.compile(r"^\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
_PLAIN_INT = re.compile(r"^\d+$")
_ZERO_WORD_RE = re.compile(r"\b(?:số\s+không|bằng\s+không|âm\s+không)\b")
_FOUR_WORD_RE = re.compile(r"\b(?:thứ\s+tư|một\s+phần\s+tư|phần\s+tư)\b")
_NON_NUMERIC_NAM_RE = re.compile(
    r"\b(?:năm\s+\d{1,4}|năm\s+(?:học|nay|ngoái|tới|trước|sau|đầu|cuối|thứ)|"
    r"(?:hàng|trong|mỗi|suốt|quanh|cả|đầu|cuối|từ|vào|đến)\s+năm)\b"
)
_NON_NUMERIC_MOT_RE = re.compile(
    r"\b(?:một\s+(?:số|vài|ít|cách|lúc|chút|nữa|phần\s+trăm|mình|khi))\b"
)
_STRUCTURAL_CAP_SINGLES = frozenset({"bước", "chương", "mục", "phần"})
_STRUCTURAL_CAP_PHRASES = frozenset(
    {
        "định lý", "định lí", "định nghĩa", "hệ quả", "bổ đề", "tính chất",
        "mệnh đề", "phương trình", "hệ phương trình", "bất phương trình",
        "hàm số", "đạo hàm", "tích phân", "vi phân", "ví dụ", "bài tập",
        "bài toán", "chú ý", "nhận xét", "lưu ý", "kết luận", "trường hợp",
        "khái niệm", "công thức", "quy tắc", "phương pháp",
    }
)


_LATEX_FRAC = re.compile(r"\\(?:d|t)?frac\s*\{([^{}]+)\}\s*\{([^{}]+)\}")
_MATH_DELIMITER = re.compile(r"(?:\\\(|\\\)|\\\[|\\\]|\$\$?)")
_MD_LINE_BULLET = re.compile(r"(?m)^[ \t]*(?:[-*•]+|\d+[.)])[ \t]+")
_MD_BOLD = re.compile(r"\*\*([^*\n]+?)\*\*")
_MD_CODE = re.compile(r"`([^`\n]+?)`")


def _normalize_math(text: str) -> str:
    """Fold math subscripts (x_{0}, x_0, x₀ -> x0) and keep superscript '^' markers."""
    value = unicodedata.normalize("NFC", text)
    previous = None
    while previous != value:
        previous = value
        value = _LATEX_SUBSCRIPT.sub(r"\1\2", value)
    value = _LATEX_SIMPLE_SUBSCRIPT.sub(r"\1\2", value)
    value = _SUB_DIGIT.sub(lambda m: m.group(1) + unicodedata.normalize("NFKC", m.group(2)), value)
    previous = None
    while previous != value:
        previous = value
        value = _LATEX_SUPERSCRIPT.sub(r"\1^\2", value)
    value = _SUPER_DIGIT.sub(lambda m: m.group(1) + "^" + unicodedata.normalize("NFKC", m.group(2)), value)
    return value


def normalize_tutor_math(text: str) -> str:
    """Fold LaTeX fractions and delimiters on top of subscript/superscript normalization."""
    value = _normalize_math(text)
    previous = None
    while previous != value:
        previous = value
        value = _LATEX_FRAC.sub(r"\1/\2", value)
    return _MATH_DELIMITER.sub("", value)


def strip_markdown_for_verification(text: str) -> str:
    """Normalize lightweight tutor Markdown (bullets, numbering, bold, code) before verification."""
    cleaned = _MD_LINE_BULLET.sub("", text)
    cleaned = _MD_BOLD.sub(r"\1", cleaned)
    cleaned = _MD_CODE.sub(r"\1", cleaned)
    return cleaned

_NUMBER_WORDS = {"một": 1, "hai": 2, "ba": 3, "bốn": 4, "năm": 5,
                 "sáu": 6, "bảy": 7, "tám": 8, "chín": 9, "mười": 10, "trăm": 100,
                 "nghìn": 1000, "ngàn": 1000, "triệu": 1_000_000, "tỉ": 1_000_000_000,
                 "tỷ": 1_000_000_000, "đôi": 2, "nửa": 0.5, "rưỡi": 0.5}


def _readings(token: str) -> set[float]:
    token = token.replace("−", "-").replace(" ", "")
    percent = token.endswith("%")
    token = token.rstrip("%").rstrip("\\")
    sign = -1 if token.startswith("-") else 1
    body = token.lstrip("-")
    readings: set[float] = set()
    if _PLAIN_INT.fullmatch(body):
        readings.add(sign * float(body))
    else:
        if _VI_THOUSANDS.fullmatch(body):
            readings.add(sign * float(body.replace(".", "").replace(",", ".")))
        if _EN_THOUSANDS.fullmatch(body):
            readings.add(sign * float(body.replace(",", "")))
        if body.count(",") == 1 and "." not in body:
            readings.add(sign * float(body.replace(",", ".")))
        if body.count(".") == 1 and "," not in body:
            readings.add(sign * float(body))
    if percent:
        readings |= {r / 100 for r in readings}
    return readings


def number_tokens(text: str) -> list[str]:
    return [m.group(0) for m in _NUMBER.finditer(_normalize_math(text))]


_LATEX_EVAL_ATOM_RE = re.compile(
    r"-?\s*\\(?:(?:d|t|c)?frac|sqrt)(?:(?:\s*\[[^\]]+\])|\s*\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}){1,2}"
)


def _support_numbers(text: str) -> set[float]:
    norm = _normalize_math(text)
    values = set()
    for token in number_tokens(norm):
        values |= _readings(token)
    for val in _extract_numeric_candidates(norm):
        values.add(val)
    folded = norm.casefold()
    if _ZERO_WORD_RE.search(folded):
        values.add(0.0)
    if _FOUR_WORD_RE.search(folded):
        values.add(4.0)
    cleaned = _NON_NUMERIC_NAM_RE.sub(" ", folded)
    cleaned = _NON_NUMERIC_MOT_RE.sub(" ", cleaned)
    for word in _WORD.findall(cleaned):
        if word in _NUMBER_WORDS:
            values.add(float(_NUMBER_WORDS[word]))
    return values


def _value_in_support(val: float, available: set[float]) -> bool:
    if val in available:
        return True
    return any(math.isclose(val, av, rel_tol=1e-6, abs_tol=1e-9) for av in available)


def unsupported_numbers(claim: str, support: str) -> list[str]:
    available = _support_numbers(support)
    raw_support = {t.replace("−", "-").replace(" ", "") for t in number_tokens(support)}
    masked_claim = claim
    if "\\" in claim:
        for match in _LATEX_EVAL_ATOM_RE.finditer(claim):
            raw_atom = match.group(0)
            try:
                val = _eval_math(_normalize_latex_numeric(raw_atom))
            except MathError:
                continue
            if _value_in_support(val, available):
                masked_claim = masked_claim.replace(raw_atom, " ", 1)
    unsupported = []
    for token in number_tokens(masked_claim):
        normalized = token.replace("−", "-").replace(" ", "")
        if normalized in raw_support:
            continue
        if not any(_value_in_support(r, available) for r in _readings(token)):
            unsupported.append(token)
    return unsupported


def proper_names(text: str) -> list[str]:
    """Mid-sentence runs of capitalised words (``Nguyễn Trãi``, ``Newton``)."""
    text = unicodedata.normalize("NFC", text)
    matches = list(_WORD.finditer(text))
    names, current = [], []

    def _is_structural_heading(parts: list[str], next_word: str | None) -> bool:
        if len(parts) != 1:
            return False
        head = parts[0].casefold()
        if head in _STRUCTURAL_CAP_SINGLES:
            return True
        return next_word is not None and f"{head} {next_word.casefold()}" in _STRUCTURAL_CAP_PHRASES

    for idx, match in enumerate(matches):
        word = match.group(0)
        titlecase = word[0].isupper() and not word.isupper()  # all-caps emphasis is not a name
        at_start = bool(_SENTENCE_START.search(text[:match.start()]))
        if titlecase and (current or not at_start):
            current.append(word)
            continue
        if current and not _is_structural_heading(current, word if not titlecase else None):
            names.append(" ".join(current))
        current = []
    if current and not _is_structural_heading(current, None):
        names.append(" ".join(current))
    return names


def unsupported_names(claim: str, support: str) -> list[str]:
    # Names are compared word by word: proper_names() joins words with single
    # spaces, so "Lotka–Volterra" or "Pierre-Simon" in the support must be
    # compared without their joiners and line breaks.
    words = _WORD.findall(unicodedata.normalize("NFC", support).casefold())
    haystack = f" {' '.join(words)} "
    return [n for n in proper_names(claim) if f" {n.casefold()} " not in haystack]


def lexical_gaps(claim: str, support: str, *, tutor_markdown: bool = False) -> dict:
    if tutor_markdown:
        clean_claim = normalize_tutor_math(strip_markdown_for_verification(claim))
        clean_support = normalize_tutor_math(strip_markdown_for_verification(support))
    else:
        clean_claim, clean_support = claim, support
    gaps = {}
    numbers = unsupported_numbers(clean_claim, clean_support)
    names = unsupported_names(clean_claim, clean_support)
    if numbers:
        gaps["numbers"] = numbers
    if names:
        gaps["names"] = names
    return gaps


_ANTONYM_PAIRS: tuple[tuple[str, str], ...] = (
    ("nở ra", "co lại"),
    ("giãn nở", "co lại"),
    ("tăng", "giảm"),
    ("đồng biến", "nghịch biến"),
    ("cực đại", "cực tiểu"),
    ("lớn nhất", "nhỏ nhất"),
    ("lớn hơn", "nhỏ hơn"),
    ("tỏa nhiệt", "thu nhiệt"),
    ("nóng chảy", "đông đặc"),
    ("hấp thụ", "giải phóng"),
    ("vô nghiệm", "có nghiệm"),
    ("hội tụ", "phân kỳ"),
    ("tỉ lệ thuận", "tỉ lệ nghịch"),
    ("tỷ lệ thuận", "tỷ lệ nghịch"),
    ("expands", "contracts"),
    ("expand", "contract"),
    ("increases", "decreases"),
    ("increase", "decrease"),
    ("always", "never"),
    ("luôn luôn", "không bao giờ"),
)
_ANTONYM_TERMS: tuple[str, ...] = tuple(
    sorted({term for a, b in _ANTONYM_PAIRS for term in (a, b)}, key=len, reverse=True)
)
_CLAUSE_SPLIT = re.compile(r"[.,;:!?()\n]+")
_NEG_SINGLE_CUES = frozenset(
    {
        "không",
        "chưa",
        "chẳng",
        "đừng",
        "chớ",
        "not",
        "never",
        "no",
        "cannot",
        "can't",
        "don't",
        "doesn't",
        "isn't",
        "aren't",
    }
)
_NEG_PAIR_CUES = frozenset(
    {
        ("không", "phải"),
        ("không", "thể"),
        ("không", "hề"),
        ("không", "còn"),
        ("chưa", "từng"),
        ("chẳng", "hề"),
    }
)
_NEG_PHRASE = re.compile(
    r"(?<!\w)(?P<neg>không\s+phải|không\s+thể|không\s+hề|chưa\s+từng|chẳng\s+hề|"
    r"không|chưa|chẳng|not|never|cannot)\s+(?P<pred>\w+(?:\s+\w+){0,3})(?!\w)"
)
_PRED_STOPWORDS = frozenset(
    {
        "là", "có", "được", "bị", "bằng", "của", "và", "với", "cho", "từ", "về", "ở",
        "trong", "trên", "dưới", "khi", "thì", "mà", "để", "nên", "vì", "do", "rằng",
        "này", "đó", "kia", "ấy", "nào", "gì", "cần", "phải", "sẽ", "đã", "đang",
        "rất", "quá", "hơn", "nhất", "các", "những", "một", "hai", "số", "cách",
        "the", "a", "an", "is", "are", "be", "to", "of", "in", "on", "for", "with",
        "that", "this",
    }
)


def _norm_grounding_text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text or "").casefold().split())


def _has_negation_before(text: str, pos: int) -> bool:
    prefix = text[max(0, pos - 28) : pos]
    if _CLAUSE_SPLIT.search(prefix):
        prefix = _CLAUSE_SPLIT.split(prefix)[-1]
    tokens = _WORD.findall(prefix)
    if not tokens:
        return False
    if tokens[-1] in _NEG_SINGLE_CUES:
        return True
    if len(tokens) >= 2 and (tokens[-2], tokens[-1]) in _NEG_PAIR_CUES:
        return True
    return len(tokens) >= 2 and tokens[-2] in _NEG_SINGLE_CUES


def _find_term_matches(text: str, term: str) -> list[re.Match[str]]:
    pattern = re.compile(r"(?<!\w)" + re.escape(term) + r"(?!\w)")
    return list(pattern.finditer(text))


def _has_affirmative_term(text: str, term: str) -> bool:
    return any(not _has_negation_before(text, m.start()) for m in _find_term_matches(text, term))


def _negated_predicates(text: str) -> list[str]:
    predicates: list[str] = []
    for clause in _CLAUSE_SPLIT.split(text):
        clause = clause.strip()
        if not clause:
            continue
        for match in _NEG_PHRASE.finditer(clause):
            pred_tail = match.group("pred")
            for term in _ANTONYM_TERMS:
                if pred_tail == term or pred_tail.startswith(term + " "):
                    predicates.append(term)
            words = pred_tail.split()
            for length in range(min(4, len(words)), 1, -1):
                candidate_words = words[:length]
                content = [w for w in candidate_words if w not in _PRED_STOPWORDS and len(w) >= 2]
                candidate = " ".join(candidate_words)
                if len(content) >= 2 and len(candidate) >= 6:
                    predicates.append(candidate)
    return list(dict.fromkeys(predicates))


def quote_contradiction(claim: str, quotes: Sequence[str] | str) -> str | None:
    """Detect direct polarity or negation contradictions between ``claim`` and cited ``quotes``."""
    claim_norm = _norm_grounding_text(claim)
    if isinstance(quotes, str):
        quotes_joined = quotes
    else:
        quotes_joined = " . ".join(q for q in quotes if isinstance(q, str) and q.strip())
    quote_norm = _norm_grounding_text(quotes_joined)
    if not claim_norm or not quote_norm:
        return None

    for left, right in _ANTONYM_PAIRS:
        claim_left, claim_right = bool(_find_term_matches(claim_norm, left)), bool(_find_term_matches(claim_norm, right))
        quote_left, quote_right = bool(_find_term_matches(quote_norm, left)), bool(_find_term_matches(quote_norm, right))
        if (
            _has_affirmative_term(claim_norm, left)
            and not claim_right
            and _has_affirmative_term(quote_norm, right)
            and not quote_left
        ) or (
            _has_affirmative_term(claim_norm, right)
            and not claim_left
            and _has_affirmative_term(quote_norm, left)
            and not quote_right
        ):
            return "antonym_contradiction"

    for pred in _negated_predicates(claim_norm):
        if _has_affirmative_term(quote_norm, pred) and pred not in set(_negated_predicates(quote_norm)):
            return "negation_contradiction"
    for pred in _negated_predicates(quote_norm):
        if _has_affirmative_term(claim_norm, pred) and pred not in set(_negated_predicates(claim_norm)):
            return "negation_contradiction"
    return relation_contradiction(claim, quotes_joined)


# --- variable/relation/value checks -------------------------------------------
# Number-set checks accept "x < -1" against "x > -1" and "x = 3, y = 2" against
# "x = 2, y = 3": every digit is present. These checks compare (variable,
# relation, value) triples between a claim and the exact quotes it cites.
_LATEX_RELATIONS = (
    (re.compile(r"\\(?:leq|le|leqslant)(?![A-Za-z])"), "≤"),
    (re.compile(r"\\(?:geq|ge|geqslant)(?![A-Za-z])"), "≥"),
    (re.compile(r"\\(?:neq|ne)(?![A-Za-z])"), "≠"),
)
_RELATION = re.compile(
    r"(?<![\w\\])([A-Za-z](?:_\{?[A-Za-z0-9]+\}?|\^[0-9]+|[0-9])?)(?![\w(])\s*(<=|>=|!=|≤|≥|⩽|⩾|≠|<|>|=)\s*"
    r"(-\s*)?(\d+(?:[.,]\d+)?)(?![\d.,]*(?:[A-Za-z(^_/]|\s*[+\-*/^·]))"
)
_REVERSED_RELATION = re.compile(
    r"(?<![\w.,\\])(-\s*)?(\d+(?:[.,]\d+)?)\s*(<=|>=|!=|≤|≥|⩽|⩾|≠|<|>|=)\s*"
    r"([A-Za-z](?:_\{?[A-Za-z0-9]+\}?|\^[0-9]+|[0-9])?)(?![\w(]|\s*[+\-*/^·])"
)
_ISOLATED_ASCII_LETTER = re.compile(r"(?<![A-Za-z])[A-Za-z]$")
_OP_ALIASES = {"<=": "≤", "⩽": "≤", ">=": "≥", "⩾": "≥", "!=": "≠"}
_FLIP_OP = {"<": ">", ">": "<", "≤": "≥", "≥": "≤", "=": "=", "≠": "≠"}
_OPPOSITE = {("<", ">"), (">", "<"), ("≤", "≥"), ("≥", "≤"), ("<", "≥"), ("≥", "<"),
             (">", "≤"), ("≤", ">"), ("=", "≠"), ("≠", "=")}


def _is_binary_rhs_prefix(prefix: str, sign_group: str | None) -> bool:
    """True when ``prefix`` ends with an arithmetic operator making the number part of a compound expression."""
    stripped = prefix.rstrip()
    if stripped.endswith(("+", "*", "/", "^", "·")):
        return True
    if stripped.endswith(("-", "−")):
        return True
    if sign_group is not None and stripped:
        if stripped[-1].isdigit() or stripped[-1] == ")":
            return True
        if _ISOLATED_ASCII_LETTER.search(stripped):
            return True
        if len(sign_group) > 1 and stripped[-1].isalnum():
            return True
    return False


def _relations(text: str) -> list[tuple[str, str, float]]:
    value = _normalize_math(text).replace("−", "-")
    for pattern, symbol in _LATEX_RELATIONS:
        value = pattern.sub(symbol, value)
    out = []
    for match in _RELATION.finditer(value):
        var = match.group(1).replace("{", "").replace("}", "").replace("_", "")
        op = _OP_ALIASES.get(match.group(2), match.group(2))
        number = float(match.group(4).replace(",", "."))
        out.append((var, op, -number if match.group(3) else number))
    for match in _REVERSED_RELATION.finditer(value):
        if _is_binary_rhs_prefix(value[: match.start()], match.group(1)):
            continue
        var = match.group(4).replace("{", "").replace("}", "").replace("_", "")
        op = _FLIP_OP[_OP_ALIASES.get(match.group(3), match.group(3))]
        number = float(match.group(2).replace(",", "."))
        out.append((var, op, -number if match.group(1) else number))
    return out


def relation_contradiction(claim: str, quotes: str) -> str | None:
    """Flag a claim whose relation or value for a variable disagrees with its quotes.

    Conservative by design: it only fires when the cited quotes state the same
    variable, and either (a) the same value with an opposite relation, or (b) an
    equality set for that variable that does not contain the claimed value.
    """
    quoted = _relations(quotes)
    if not quoted:
        return None
    by_var: dict[str, list[tuple[str, float]]] = {}
    for var, op, number in quoted:
        by_var.setdefault(var, []).append((op, number))
    for var, op, number in _relations(claim):
        stated = by_var.get(var)
        if not stated:
            continue
        if any(q_number == number and (op, q_op) in _OPPOSITE for q_op, q_number in stated):
            return "relation_contradiction"
        equalities = {q_number for q_op, q_number in stated if q_op == "="}
        if op == "=" and equalities and number not in equalities:
            return "value_contradiction"
    return None
