"""Deterministic item checks (§5.5): answer leaks, item-writing rules, grounding.

Each check returns flag codes; they never decide on their own that an item is
wrong. The negative-stem rule is auto-fixed (lower-case "không" in a negative
question is upper-cased) and reported.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from pathlib import Path

from ...contracts.citations import quotes_text
from ...contracts.errors import norm_key
from ...grounding.lexical import quote_contradiction, unsupported_numbers
from ...grounding.safe_math import MathError, close, evaluate, normalize_latex_numeric
from .visual_check import visual_support_text

_BANNED = ("tất cả các đáp án", "tất cả đáp án", "cả a và b", "cả a, b", "không có đáp án nào",
           "các đáp án trên", "all of the above", "none of the above", "both a and b")
# Byte-identical to services/learning/app/modules/exam_export/latex_allowlist.json
# (tests enforce it), so items accepted here compile in the exam export.
LATEX_ALLOWLIST_PATH = Path(__file__).resolve().parents[2] / "contracts" / "latex_allowlist.json"
_LATEX_ALLOWLIST = json.loads(LATEX_ALLOWLIST_PATH.read_text(encoding="utf-8"))
LATEX_MATH_COMMANDS = frozenset(_LATEX_ALLOWLIST["math_commands"])
LATEX_MATH_ENVS = frozenset(_LATEX_ALLOWLIST["math_environments"])
LATEX_FORBIDDEN = frozenset(_LATEX_ALLOWLIST["forbidden_commands"])
_TEX_COMMAND_RE = re.compile(r"\\([A-Za-z]+[0-9]*|[^A-Za-z\s]|\s)")
_TEX_ENV_RE = re.compile(r"\\(begin|end)\s*\{([^{}]+)\}")
# Outside math: a command word (\frac) or a math exponent/subscript (x^2, a_n, 10^{-3}, a_{n+1})
# while permitting multi-char snake_case identifiers (user_id, max_val) and backtick code spans.
_TEXT_COMMAND_RE = re.compile(r"\\([A-Za-z]+)")
_CODE_SPAN_RE = re.compile(r"```[\s\S]*?```|`[^`\n]+`")
_TEXT_SUPERSCRIPT_RE = r"[A-Za-z0-9)\]}]\s*\^\s*[-+({A-Za-z0-9]"
_TEXT_SUBSCRIPT_RE = (
    r"(?:(?<![A-Za-z0-9_])[A-Za-z0-9)\]}]\s*_\s*(?:\{|[0-9]+(?![A-Za-z_])|[A-Za-z](?![A-Za-z0-9_]))"
    r"|[A-Za-z]+\s*_\s*\{)"
)
_TEXT_SCRIPT_RE = re.compile(rf"{_TEXT_SUPERSCRIPT_RE}|{_TEXT_SUBSCRIPT_RE}")
_NEGATIVE = re.compile(
    r"\b(?:(không|chẳng)(?=\s+(?:phải|đúng|là|thuộc|có|được|nằm|chính\s+xác|bao\s+gồm|xuất\s+hiện))|(ngoại\s+trừ))\b",
    re.IGNORECASE,
)
_WORDS = re.compile(r"\w+", re.UNICODE)

_DOC_REF_PREFIX_RE = re.compile(
    r"^(?:(?:theo|dựa\s+(?:vào|trên))\s+(?:tài\s+liệu|ngữ\s+liệu|bài\s+học|"
    r"nội\s+dung(?:\s+(?:đã\s+học|đã\s+cho|trên|trong\s+bài))?|kiến\s+thức\s+đã\s+học|"
    r"giáo\s+trình|sách\s+giáo\s+khoa)|ngữ\s+cảnh)\s*[,:]\s*",
    re.IGNORECASE | re.UNICODE,
)
_RAW_CITATION_TAG_RE = re.compile(r"\[S\d+(?:\.\d+)?\]")
# "trong hình 4 cạnh", "hình 3 lần", "hình 3 chiều": a shape count/dimension, not a figure number.
_NOT_SHAPE_COUNT = (
    r"(?!\d)(?!\.\d)"
    r"(?!\s*(?:cạnh|góc|đỉnh|mặt|chiều|điểm|đoạn|đường|tam\s*giác|tứ\s*giác|ô|lần|phần)\b)"
)
_NUMBERED_VISUAL_REF_RE = re.compile(
    r"\b(?:hình(?:\s*(?:vẽ|ảnh|minh\s*họa))?|sơ\s*đồ|đồ\s*thị|biểu\s*đồ|figure|fig\.?)"
    r"\s+\d+(?:\.\d+)*" + _NOT_SHAPE_COUNT,
    re.IGNORECASE | re.UNICODE,
)
_NUMBERED_TABLE_REF_RE = re.compile(
    r"\b(?:bảng(?:\s+(?:số\s+liệu|biến\s+thiên|từ\s+vựng))?|table)"
    r"\s+\d+(?:\.\d+)*(?!\d)(?!\.\d)(?!\s*(?:cột|hàng|dòng|ô|chiều|lần|phần)\b)",
    re.IGNORECASE | re.UNICODE,
)
_VISUAL_REF_RE = re.compile(
    r"(?:dựa\s+(?:vào|trên)|quan\s+sát|nhìn\s+vào|xem|theo|trong|ở|từ)\s+"
    r"(?:hình\s*(?:vẽ|bên|trên|dưới|sau|minh\s*họa|\d+(?:\.\d+)*" + _NOT_SHAPE_COUNT + r"|"
    r"ảnh(?!\s+(?:phản\s+xạ|ảo|thật)))|"
    r"sơ\s*đồ\s*(?:bên|trên|dưới|sau|\d+(?:\.\d+)*)|"
    r"đồ\s*thị\s*(?:bên|trên|dưới|sau|\d+(?:\.\d+)*)|"
    r"biểu\s*đồ\s*(?:bên|trên|dưới|sau|\d+(?:\.\d+)*)|"
    r"ảnh\s*(?:bên|trên|dưới|sau))|"
    r"\bnhư\s+(?:hình(?:\s+(?:vẽ|minh\s*họa|bên|trên|dưới|sau))?(?=\s|[.,;:!?)]|$)"
    r"(?!\s+(?:vuông|chữ\s+nhật|bình\s+hành|thoi|thang|tròn|tam\s*giác|tứ\s*giác|"
    r"đa\s*giác|nón|trụ|cầu|chóp|lăng\s+trụ|hộp|lập\s+phương|cạnh|chiều))|"
    r"sơ\s*đồ(?:\s+(?:vẽ|bên|trên|dưới|sau))?|đồ\s*thị(?:\s+(?:bên|trên|dưới|sau))?|"
    r"biểu\s*đồ(?:\s+(?:bên|trên|dưới|sau))?)|"
    r"\b(?:hình\s+(?:vẽ\s+)?(?:bên|trên|dưới|sau|\d+(?:\.\d+)+)|"
    r"sơ\s*đồ\s+(?:bên|trên|dưới|sau|\d+(?:\.\d+)+)|"
    r"đồ\s*thị\s+(?:bên|trên|dưới|sau|\d+(?:\.\d+)+)|"
    r"biểu\s*đồ\s+(?:bên|trên|dưới|sau|\d+(?:\.\d+)+)|"
    r"hình\s+ảnh\s+(?:bên|trên|dưới|sau|đã\s+cho|trên\s+đây))\b|"
    r"\b(?:based\s+on|refer\s+to|look\s+at|from|see)\s+the\s+"
    r"(?:image|figure|diagram|graph|chart|picture|illustration)\b|"
    r"\b(?:figure|fig\.?)\s+\d+(?:\.\d+)*\b",
    re.IGNORECASE | re.UNICODE,
)
_UNRESOLVED_EQ_NUM_RE = re.compile(
    r"\b(?:phương\s*trình|hệ(?:\s+phương\s*trình)?|bất\s*phương\s*trình|"
    r"điều\s*kiện|công\s*thức|biểu\s*thức|đẳng\s*thức|hệ\s*thức|tính\s*chất)"
    r"\s*\(\s*\d+(?:\.\d+)+\s*\)|"
    r"\b(?:định\s*l[íý]|hệ\s*quả|bổ\s*đề|ví\s*dụ|thí\s*nghiệm|bảng|mục)"
    r"\s+\d+(?:\.\d+)+\b",
    re.IGNORECASE | re.UNICODE,
)
_DOC_CONTEXT_TABLE_RE = re.compile(
    r"\b(?:bảng\s+(?:dưới\s+đây|trên(?:\s+đây)?|bên|sau(?:\s+đây)?|"
    r"số\s+liệu\s+(?:trên|dưới|sau)|biến\s+thiên\s+(?:bên|trên|dưới|sau)|"
    r"từ\s+vựng(?:\s+(?:dưới\s+đây|trên|trọng\s+điểm|sau))?)|"
    r"theo\s+bảng\s+(?:trên|dưới|sau|từ\s+vựng))\b",
    re.IGNORECASE | re.UNICODE,
)
_DOC_CONTEXT_NON_TABLE_RE = re.compile(
    r"\b(?:đoạn\s+(?:văn|thông\s+tin|trích)\s+(?:trên|dưới|đã\s+cho|bên)|"
    r"theo\s+(?:đoạn\s+(?:văn|thông\s+tin|trích)|bài\s+đọc)|"
    r"từ\s+điển\s+(?:trong\s+bài|từ\s+vựng\s+đã\s+cho)|"
    r"trích\s+(?:từ\s+)?tài\s+liệu|trong\s+tài\s+liệu|"
    r"mục\s+lục(?:\s+giáo\s+trình)?|phạm\s+vi\s+chương\s+\d+|"
    r"(?:ở|tại|xem|trong)\s+(?:trang|mục|chương)\s+\d+)\b|"
    r"\(\s*(?:trang|tr\.|mục)\s*\d+(?:\s*[-–]\s*\d+)?\s*\)|"
    # "Bài 5 trang 42", "Ví dụ 2 (tr. 30)", "SGK trang 12": a pointer into the book.
    r"\b(?:bài(?:\s+tập)?|ví\s*dụ|câu|hoạt\s+động)\s+\d+[a-z]?\s*[,(:]?\s*(?:trang|tr\.)\s*\d+|"
    r"\b(?:sgk|sbt|sách\s+giáo\s+khoa|sách\s+bài\s+tập)\s*[,(:]?\s*(?:trang|tr\.)\s*\d+",
    re.IGNORECASE | re.UNICODE,
)


def _options(item) -> tuple[list[str], list[str]]:
    if item["type"] == "single_choice":
        return [item["correct_answer"]], [d["text"] for d in item["distractors"]]
    if item["type"] == "multiple_choice":
        return list(item["correct_answers"]), [d["text"] for d in item["distractors"]]
    return [], []


def _ngrams(text, n=3):
    words = [w.casefold() for w in _WORDS.findall(unicodedata.normalize("NFC", text))]
    return {tuple(words[i:i + n]) for i in range(len(words) - n + 1)}


def fix_negative_stem(item) -> tuple[dict, list[str]]:
    key = "stem" if "stem" in item else "context"
    text = item[key]
    if any(word in text for word in ("KHÔNG", "CHẲNG", "NGOẠI TRỪ")) or not _NEGATIVE.search(text):
        return item, []
    fixed = _NEGATIVE.sub(lambda m: m.group(0).upper(), text)
    return {**item, key: fixed}, ["negative_stem_auto_uppercased"]


def clean_document_reference_prefix(item: dict) -> dict:
    """Strip harmless leading doc-reference boilerplate without changing meaning."""
    key = "stem" if "stem" in item else "context" if "context" in item else None
    if key is None or not isinstance(item.get(key), str):
        return item
    text = unicodedata.normalize("NFC", item[key]).lstrip()
    match = _DOC_REF_PREFIX_RE.match(text)
    if not match:
        return item
    remainder = text[match.end() :].lstrip()
    if len(remainder) < 12:
        return item
    if remainder[0].isalpha():
        remainder = remainder[0].upper() + remainder[1:]
    return {**item, key: remainder}


def text_external_reference_issue(text: str, *, has_table: bool = False, has_figure: bool = False) -> str | None:
    """Return an issue code if ``text`` depends on unseen external/visual/doc refs.

    ``has_table`` / ``has_figure``: the item prints an evidence table / figure (``blocks``),
    so "bảng sau" / "hình sau" refer to something the student sees.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    norm = unicodedata.normalize("NFC", text)
    if _RAW_CITATION_TAG_RE.search(norm):
        return "raw_citation_tag"
    # Textbook figure/table numbers (e.g. "Hình 5.3", "Bảng 2") are meaningless on an
    # exam sheet even when a figure or table block is attached; require "hình sau"/"bảng sau".
    if _NUMBERED_VISUAL_REF_RE.search(norm):
        return "missing_visual_reference"
    if not has_figure and _VISUAL_REF_RE.search(norm):
        return "missing_visual_reference"
    if _NUMBERED_TABLE_REF_RE.search(norm):
        return "missing_document_context"
    if _UNRESOLVED_EQ_NUM_RE.search(norm):
        return "unresolved_equation_number"
    has_inline_table = norm.count("|") >= 4 and "\n" in norm
    if not has_inline_table and not has_table and _DOC_CONTEXT_TABLE_RE.search(norm):
        return "missing_document_context"
    if _DOC_CONTEXT_NON_TABLE_RE.search(norm):
        return "missing_document_context"
    return None


_OUTER_DOLLAR_UNIT_RE = re.compile(r"^\$\$\s*([\s\S]+?)\s*\$\$$|^\$\s*([^$]+?)\s*\$(?:\s*(.+))?$", re.DOTALL)
_OUTER_PAREN_UNIT_RE = re.compile(r"^\\\(\s*([\s\S]+?)\s*\\\)(?:\s*(.+))?$|^\\\[\s*([\s\S]+?)\s*\\\]$", re.DOTALL)
_LATEX_UNIT_CMD_RE = re.compile(
    r"(?:\s*(?:\\[,;:!]|~))*\s*\\(?:text|mathrm|mathbf|mathsf|operatorname)\s*\{([^{}]*)\}\s*$"
)
_KNOWN_UNIT_NAMES = (
    r"km/h|m/s\^2|m/s\^\{2\}|m/s|g/mol|kg/m\^3|kg/m\^\{3\}|g/cm\^3|g/cm\^\{3\}|"
    r"cm\^3|cm\^\{3\}|cm\^2|cm\^\{2\}|dm\^3|dm\^\{3\}|dm\^2|dm\^\{2\}|"
    r"mm\^3|mm\^\{3\}|mm\^2|mm\^\{2\}|m\^3|m\^\{3\}|m\^2|m\^\{2\}|"
    r"\\circ\s*[CFK]?|°\s*[CFK]?|°|\\Omega|Ω|"
    r"cm|dm|mm|km|kg|mg|mmol|mol|lít|lit|mL|ml|"
    r"giờ|gio|phút|phut|giây|min|rad|độ|do|đvC|amu|"
    r"Hz|Pa|atm|bar|N|J|W|V|A|K|L|h|s|g|m|l"
)
_TRAILING_KNOWN_UNIT_RE = re.compile(rf"(?:\s+|(?<=[\d}}\)]))\s*({_KNOWN_UNIT_NAMES})\s*$")
_ALLOWED_UNIT_FULL_RE = re.compile(rf"^(?:{_KNOWN_UNIT_NAMES})$")
_NEGATION_PHRASE_RE = re.compile(
    r"\b(?:không\s+phải|không\s+hề|không\s+có|không\s+thể|không|chẳng|chưa)\b",
    re.IGNORECASE | re.UNICODE,
)


def _norm_unit(raw: str) -> str:
    return "".join(unicodedata.normalize("NFC", raw).split()).replace("{", "").replace("}", "").casefold()


def _parse_pure_numeric_option(text: str) -> tuple[float, str] | None:
    """Parse an option representing a single numeric scalar (+ optional known physical unit)."""
    if not isinstance(text, str):
        return None
    s = unicodedata.normalize("NFC", text).strip()
    if not s or ";" in s or "=" in s:
        return None
    core = s
    unit_raw = ""
    if m := _OUTER_DOLLAR_UNIT_RE.match(s):
        if m.group(1) is not None:
            core = m.group(1).strip()
        else:
            core = (m.group(2) or "").strip()
            unit_raw = (m.group(3) or "").strip()
    elif m := _OUTER_PAREN_UNIT_RE.match(s):
        if m.group(1) is not None:
            core = m.group(1).strip()
            unit_raw = (m.group(2) or "").strip()
        else:
            core = (m.group(3) or "").strip()
    if "$" in core or "$" in unit_raw:
        return None
    if unit_raw:
        if not _ALLOWED_UNIT_FULL_RE.fullmatch(unit_raw):
            return None
    elif u_cmd := _LATEX_UNIT_CMD_RE.search(core):
        candidate = u_cmd.group(1).strip()
        if candidate and not _ALLOWED_UNIT_FULL_RE.fullmatch(candidate):
            return None
        unit_raw = candidate
        core = core[: u_cmd.start()].strip()
    elif u_tail := _TRAILING_KNOWN_UNIT_RE.search(core):
        unit_raw = u_tail.group(1).strip()
        core = core[: u_tail.start()].strip()
    if not core or (not any(ch.isdigit() for ch in core) and r"\pi" not in core and "π" not in core):
        return None
    try:
        val = evaluate(normalize_latex_numeric(core))
    except MathError:
        return None
    return val, _norm_unit(unit_raw)


def has_equivalent_numeric_options(options: list[str]) -> bool:
    """True when two options express the same numeric scalar with identical units."""
    parsed = [res for opt in options if (res := _parse_pure_numeric_option(opt)) is not None]
    for idx, (val_a, unit_a) in enumerate(parsed):
        for val_b, unit_b in parsed[idx + 1 :]:
            if unit_a != unit_b:
                continue
            tol = max(abs(val_a) * 1e-9, abs(val_b) * 1e-9, 1e-9)
            if close(val_a, val_b, tol):
                return True
    return False


def has_trivial_negation_pair(statements: list[dict]) -> bool:
    """True when a true/false cluster has opposite-truth statements differing only by a negation cue."""
    parsed: list[tuple[bool, bool, str]] = []
    for stmt in statements:
        if not isinstance(stmt, dict) or not isinstance(stmt.get("text"), str) or not isinstance(stmt.get("truth"), bool):
            continue
        text = unicodedata.normalize("NFC", stmt["text"])
        has_neg = bool(_NEGATION_PHRASE_RE.search(text))
        base = " ".join(norm_key(_NEGATION_PHRASE_RE.sub(" ", text)).split())
        parsed.append((stmt["truth"], has_neg, base))
    for i, (truth_a, neg_a, base_a) in enumerate(parsed):
        if len(base_a) < 8:
            continue
        for truth_b, neg_b, base_b in parsed[i + 1 :]:
            if truth_a != truth_b and neg_a != neg_b and base_a == base_b:
                return True
    return False


def _student_visible_text_fields(item: dict) -> list[str]:
    fields: list[str] = []
    for key in ("stem", "context", "correct_answer"):
        if isinstance(item.get(key), str):
            fields.append(item[key])
    for val in item.get("correct_answers") or []:
        if isinstance(val, str):
            fields.append(val)
    for d in item.get("distractors") or []:
        if isinstance(d, dict) and isinstance(d.get("text"), str):
            fields.append(d["text"])
    for s in item.get("statements") or []:
        if isinstance(s, dict) and isinstance(s.get("text"), str):
            fields.append(s["text"])
    ans = item.get("answer")
    if isinstance(ans, dict) and isinstance(ans.get("value"), str):
        fields.append(ans["value"])
    return fields


_VARIATION_WORD_RE = re.compile(r"\bbảng\s+(?:biến\s+thiên|xét\s+dấu)\b", re.IGNORECASE | re.UNICODE)
_NON_TABLE_VISUAL_WORD_RE = re.compile(r"\b(?:đồ\s*thị|sơ\s*đồ|biểu\s*đồ)\b", re.IGNORECASE | re.UNICODE)


def find_external_reference_issues(item: dict) -> list[str]:
    """Scan student-visible fields for references to unseen external material."""
    issues: list[str] = []
    visible_blocks = [
        b
        for b in item.get("blocks") or []
        if isinstance(b, dict) and b.get("placement", "stem") != "solution"
    ]
    kinds = {b.get("kind") for b in visible_blocks}
    has_table = "table" in kinds or "variation_table" in kinds
    has_figure = bool(kinds & {"image", "function_plot", "chem_structure"})
    for field_text in _student_visible_text_fields(item):
        # "Cho bảng biến thiên như hình vẽ sau" with a variation_table block is self-contained,
        # whereas "Quan sát đồ thị sau" with only a variation_table still needs a plot/image.
        field_has_figure = has_figure or (
            "variation_table" in kinds
            and bool(_VARIATION_WORD_RE.search(field_text))
            and not _NON_TABLE_VISUAL_WORD_RE.search(field_text)
        )
        issue = text_external_reference_issue(
            field_text, has_table=has_table, has_figure=field_has_figure
        )
        if issue:
            issues.append(issue)
    return list(dict.fromkeys(issues))


def is_valid_thpt_4char_numeric(raw: str) -> bool:
    """Validate THPT 2025 Part III answer (1..4 chars from '-', ',', '0'..'9')."""
    val = raw.strip().replace(".", ",")
    if not val or len(val) > 4:
        return False
    if any(ch not in "-0123456789," for ch in val):
        return False
    if val.count("-") > 1 or ("-" in val and not val.startswith("-")):
        return False
    if val.count(",") > 1 or val.startswith((",", "-,")) or val.endswith(","):
        return False
    try:
        num = float(val.replace(",", "."))
    except ValueError:
        return False
    return math.isfinite(num)


def _is_escaped_at(text: str, index: int) -> bool:
    backslashes = 0
    pos = index - 1
    while pos >= 0 and text[pos] == "\\":
        backslashes += 1
        pos -= 1
    return (backslashes % 2) == 1


def _split_math(text: str) -> tuple[list[tuple[str, str]], str | None]:
    """Split like Learning's ``tokenize_math_text``: ("text" | "math", chunk) tokens.

    Returns ``(tokens, issue)``; ``issue`` is set when a delimiter is not closed.
    """
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    tokens: list[tuple[str, str]] = []
    buf: list[str] = []
    i, n = 0, len(norm)

    def flush() -> None:
        if buf:
            tokens.append(("text", "".join(buf)))
            buf.clear()

    while i < n:
        if norm[i] == "\\" and i + 1 < n and norm[i + 1] == "$":
            buf.append("\\$")
            i += 2
            continue
        for opener, closer in (("$$", "$$"), ("\\[", "\\]"), ("\\(", "\\)")):
            if norm.startswith(opener, i) and not _is_escaped_at(norm, i):
                flush()
                pos, end = i + len(opener), -1
                while pos < n:
                    if norm.startswith(closer, pos) and not _is_escaped_at(norm, pos):
                        end = pos
                        break
                    pos += 1
                if end < 0:
                    return tokens, "unclosed_math"
                tokens.append(("math", norm[i + len(opener):end]))
                i = end + len(closer)
                break
        else:
            if norm[i] == "$":
                flush()
                pos, end = i + 1, -1
                while pos < n:
                    if norm[pos] == "$" and not _is_escaped_at(norm, pos):
                        if norm.startswith("$$", pos):
                            return tokens, "nested_math_delimiters"
                        end = pos
                        break
                    pos += 1
                if end < 0:
                    return tokens, "unclosed_math"
                tokens.append(("math", norm[i + 1:end]))
                i = end + 1
            else:
                buf.append(norm[i])
                i += 1
    flush()
    return tokens, None


def _math_issue(expr: str) -> str | None:
    """Mirror of Learning's ``validate_math_expression`` (same allowlist file)."""
    expr = expr.strip()
    if not expr:
        return "empty_math"
    if "^^" in expr:
        return "obfuscated_tex"
    for idx, ch in enumerate(expr):
        if ch in "%#" and not _is_escaped_at(expr, idx):
            return f"unescaped_char:{ch}"
    depth, i = 0, 0
    while i < len(expr):
        if expr[i] == "\\" and i + 1 < len(expr):
            i += 2
            continue
        if expr[i] == "{":
            depth += 1
        elif expr[i] == "}":
            depth -= 1
            if depth < 0:
                return "unbalanced_brace"
        i += 1
    if depth:
        return "unbalanced_brace"
    left_right = 0
    for match in _TEX_COMMAND_RE.finditer(expr):
        raw = match.group(1)
        cmd = raw.rstrip("*") if len(raw) > 1 else raw
        if cmd.lower() in LATEX_FORBIDDEN or raw.lower() in LATEX_FORBIDDEN:
            return f"forbidden_tex:{raw}"
        if cmd not in LATEX_MATH_COMMANDS:
            return f"unsupported_tex:{raw}"
        if cmd == "left":
            left_right += 1
        elif cmd == "right":
            left_right -= 1
            if left_right < 0:
                return "unbalanced_left_right"
    if left_right:
        return "unbalanced_left_right"
    envs = list(_TEX_ENV_RE.finditer(expr))
    stack: list[str] = []
    for match in envs:
        kind, name = match.group(1), match.group(2).strip()
        if name not in LATEX_MATH_ENVS:
            return f"unsupported_env:{name}"
        if kind == "begin":
            stack.append(name)
        elif not stack or stack.pop() != name:
            return "unbalanced_env"
    if stack:
        return "unbalanced_env"
    env_idx = env_depth = 0
    for idx, ch in enumerate(expr):
        while env_idx < len(envs) and idx >= envs[env_idx].start():
            env_depth += 1 if envs[env_idx].group(1) == "begin" else -1
            env_idx += 1
        if ch == "&" and env_depth == 0 and not _is_escaped_at(expr, idx):
            return "ampersand_outside_env"
    return None


def find_latex_syntax_issues(texts: list[str]) -> list[str]:
    """Issues that would make Learning's exam export reject or misprint the text.

    Math regions follow the shared allowlist (``contracts/latex_allowlist.json``,
    byte-identical to Learning's copy). Outside math, a TeX command or a ``^``/``_``
    exponent would be printed literally, so they are reported too.
    """
    issues: list[str] = []
    for text in texts:
        if not isinstance(text, str) or not text:
            continue
        if any(ord(ch) < 32 and ch not in "\n\r\t" for ch in text):
            issues.append("control_char")
            continue
        tokens, issue = _split_math(text)
        if issue:
            issues.append(issue)
        for kind, chunk in tokens:
            if kind == "math":
                if found := _math_issue(chunk):
                    issues.append(found)
                continue
            plain = _CODE_SPAN_RE.sub(" ", chunk)
            if match := _TEXT_COMMAND_RE.search(plain):
                issues.append(f"tex_outside_math:{match.group(1)}")
            elif _TEXT_SCRIPT_RE.search(plain):
                issues.append("math_outside_delimiters")
    return list(dict.fromkeys(issues))


def item_text_fields(item: dict) -> list[str]:
    """Texts the exam export typesets as rich text (math allowed).

    A short answer's ``answer.value`` is printed as plain text (every character
    escaped), so it is not part of the LaTeX contract.
    """
    fields: list[str] = []
    for key in ("stem", "context", "explanation", "rubric", "model_answer", "correct_answer"):
        if isinstance(item.get(key), str):
            fields.append(item[key])
    for val in item.get("correct_answers") or []:
        if isinstance(val, str):
            fields.append(val)
    for d in item.get("distractors") or []:
        if isinstance(d, dict) and isinstance(d.get("text"), str):
            fields.append(d["text"])
    for s in item.get("statements") or []:
        if isinstance(s, dict) and isinstance(s.get("text"), str):
            fields.append(s["text"])
    for block in item.get("blocks") or []:
        if isinstance(block, dict):
            fields.extend(str(v) for v in (block.get("caption"), *(block.get("headers") or [])) if v)
            fields.extend(str(c) for row in block.get("rows") or [] if isinstance(row, list) for c in row if c)
    return fields


def deterministic_flags(
    item: dict,
    unit_text: str,
    *,
    answer_format: str | None = None,
) -> list[str]:
    flags = []
    correct, distractors = _options(item)
    stem = item.get("stem", item.get("context", ""))
    stem_key = norm_key(stem)
    options = correct + distractors
    if options:
        if any(len(norm_key(c)) >= 4 and norm_key(c) in stem_key for c in correct):
            flags.append("answer_in_stem")
        lengths = [len(o) for o in options]
        if distractors and max(len(c) for c in correct) > 1.6 * max(len(d) for d in distractors) and max(lengths) > 20:
            flags.append("correct_option_longest")
        if min(lengths) and max(lengths) / min(lengths) > 3 and max(lengths) > 20:
            flags.append("option_length_imbalance")
        if any(any(b in norm_key(o) for b in _BANNED) for o in options):
            flags.append("banned_option_phrase")
        stem_grams = _ngrams(stem)
        echo_correct = any(_ngrams(c) & stem_grams for c in correct)
        echo_distractor = any(_ngrams(d) & stem_grams for d in distractors)
        if echo_correct and not echo_distractor:
            flags.append("correct_echoes_stem")
        if has_equivalent_numeric_options(options):
            flags.append("equivalent_numeric_options")
    # Numbers in the key must exist in the unit (or student-visible visual figures) unless a verified computation produced them.
    vis_support = visual_support_text(item)
    number_support = f"{unit_text}\n{vis_support}" if vis_support else unit_text
    if item["type"] in ("single_choice", "multiple_choice"):
        if not item.get("computation_verified") and any(unsupported_numbers(c, number_support) for c in correct):
            flags.append("key_number_not_in_source")
        ev_quotes = quotes_text(item.get("evidence") or [])
        if ev_quotes and any(quote_contradiction(c, ev_quotes) is not None for c in correct):
            flags.append("key_contradicts_evidence")
    elif item["type"] == "short_answer" and item["answer"]["kind"] == "number":
        if not item["answer"]["computation_verified"] and unsupported_numbers(item["answer"]["value"], number_support):
            flags.append("key_number_not_in_source")
    elif item["type"] == "true_false_4":
        for statement in item["statements"]:
            if statement["truth"] and unsupported_numbers(statement["text"], number_support):
                flags.append("true_statement_number_not_in_source")
                break
        for statement in item["statements"]:
            if statement["truth"]:
                stmt_quotes = quotes_text(statement.get("evidence") or [])
                if stmt_quotes and quote_contradiction(statement["text"], stmt_quotes) is not None:
                    flags.append("true_statement_contradicts_evidence")
                    break
        if has_trivial_negation_pair(item["statements"]):
            flags.append("true_false_trivial_negation_pair")
    elif item["type"] == "short_essay":
        rubric_key = " ".join(norm_key(item.get("rubric", "")).split())
        model_key = " ".join(norm_key(item.get("model_answer", "")).split())
        if rubric_key and len(rubric_key) >= 12 and rubric_key == model_key:
            flags.append("essay_rubric_copies_model_answer")
    if answer_format == "thpt_4char_numeric" and item.get("type") == "short_answer":
        ans = item.get("answer") or {}
        if ans.get("kind") != "number" or not is_valid_thpt_4char_numeric(str(ans.get("value") or "")):
            flags.append("thpt_4char_numeric_invalid")
    if find_latex_syntax_issues(item_text_fields(item)):
        flags.append("latex_math_syntax_issue")
    return flags
