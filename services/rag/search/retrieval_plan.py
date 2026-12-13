"""Conservative, inspectable query plans for educational text, not an LLM router."""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

PLAN_VERSION = "idp-text-search-plan-5"
_COMPARE = re.compile(r"^(?:so sánh|compare)\s+(.+?)\s+(?:và|với|and|with)\s+(.+?)[?.!]*$", re.IGNORECASE)
# Numbered statement and table-caption labels match the chunker's units (text_units).
_ANCHOR = re.compile(
    r"(?<!\w)(bài tập|câu hỏi|bài|câu|ví dụ|hoạt động|định nghĩa|định lý|định lí|"
    r"tính chất|hệ quả|bổ đề|bảng|chương|chapter|phần|chủ đề|unit|exercise|problem|"
    r"question|example|activity|definition|theorem|lemma|corollary|table|section|"
    r"mục|slide|trang|page)\s+(\d+(?:\.\d+)*)(?!\w|\.\d)",
    re.IGNORECASE,
)
_UNACCENTED_ANCHOR = re.compile(
    r"(?<!\w)(bai tap|cau hoi|bai|cau|vi du|hoat dong|dinh nghia|dinh ly|dinh li|"
    r"tinh chat|he qua|bo de|bang|chuong|phan|chu de|muc)\s+(\d+(?:\.\d+)*)(?!\w|\.\d)",
    re.IGNORECASE,
)
_ROMAN_TO_INT = {
    "i": "1",
    "ii": "2",
    "iii": "3",
    "iv": "4",
    "v": "5",
    "vi": "6",
    "vii": "7",
    "viii": "8",
    "ix": "9",
    "x": "10",
    "xi": "11",
    "xii": "12",
}
_ROMAN_ANCHOR_CASE_MIXED = re.compile(
    r"(?<!\w)((?i:chương|chuong|chapter|phần|phan))\s+(XII|XI|X|IX|VIII|VII|VI|IV|V|III|II|I|xii|xi|ix|viii|vii|vi|iv|iii|ii)(?!\w)"
)
_ROMAN_ANCHOR_LOWER_CHAPTER = re.compile(
    r"(?<!\w)((?i:chương|chuong|chapter))\s+(i|v|x)(?!\w)"
)
_ACCENTED_LABEL = dict(
    zip(
        (
            "bai tap",
            "cau hoi",
            "bai",
            "cau",
            "vi du",
            "hoat dong",
            "dinh nghia",
            "dinh ly",
            "dinh li",
            "tinh chat",
            "he qua",
            "bo de",
            "bang",
            "chuong",
            "phan",
            "chu de",
            "muc",
        ),
        (
            "bài tập",
            "câu hỏi",
            "bài",
            "câu",
            "ví dụ",
            "hoạt động",
            "định nghĩa",
            "định lý",
            "định lý",
            "tính chất",
            "hệ quả",
            "bổ đề",
            "bảng",
            "chương",
            "phần",
            "chủ đề",
            "mục",
        ),
    )
)
# Map variant/English structural labels onto canonical Vietnamese equivalents.
_LABEL_ALIAS = {"định lí": "định lý", "chapter": "chương", "unit": "bài"}
_STOP = set(
    ["a", "an", "the", "is", "are", "of", "in", "on", "for", "to", "and", "or", "with", "what", "how", "which", "compare", "versus", "và", "với", "của", "là", "có", "các", "những", "một", "về", "ở", "cho", "nào", "gì", "hãy", "so", "sánh", "sự", "giữa", "tại", "sao", "như", "thế", "trong", "khi", "được", "cần", "hỏi", "nêu", "biết", "theo", "từ", "đến", "này", "đó", "kia", "để", "mà", "hay", "hoặc", "nhưng", "nếu", "thì", "vì", "bởi", "do"]
)


def normalized(text):
    return unicodedata.normalize("NFC", text).casefold()


_LATEX_SCRIPT = re.compile(r"[_^]\{([^{}]*)\}")
_LATEX_BARE_SUBSCRIPT = re.compile(r"(?<=[^\W_])_(\d|[A-Za-z])(?![^\W_])")
_LATEX_BARE_SUPERSCRIPT = re.compile(r"(?<=[^\W_])\^(\d+)(?![^\W_])")
_LATEX_FRACTION = re.compile(r"\\[dt]?frac\{([^{}]*)\}\{([^{}]*)\}")
_LATEX_BLACKBOARD = re.compile(r"\\mathbb\{([A-Z])\}")
_LATEX_COMMAND = re.compile(r"\\([A-Za-z]+)")
_ATOM = re.compile(r"[^\W_]+")
_GREEK = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε",
    "theta": "θ", "lambda": "λ", "mu": "μ", "pi": "π", "rho": "ρ", "sigma": "σ", "tau": "τ",
    "phi": "φ", "varphi": "φ", "omega": "ω", "Delta": "Δ", "Omega": "Ω", "Sigma": "Σ",
}
_LATEX_GREEK = re.compile(r"\\(" + "|".join(sorted(_GREEK, key=len, reverse=True)) + r")(?![A-Za-z])")
_FUNCTIONS = {"sin", "cos", "tan", "cot", "ln", "log", "exp", "lim", "max", "min"}
# AB² and AB^{2} must give the same term; scripts are already flattened (y_{1} -> y1).
# ℝ and \mathbb{R} give "r", as NFKC does in the Tutor fallback.
_SCRIPT_DIGITS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉ℝℕℤℚℂ", "01234567890123456789RNZQC")


def _fraction(match):
    top, bottom = match.group(1).strip(), match.group(2).strip()
    if _ATOM.fullmatch(top) and _ATOM.fullmatch(bottom):
        return f" {top}/{bottom} {top} {bottom} "  # "y1/y2" as typed, and each part
    return f" {top} {bottom} "


def _command(match):
    name = match.group(1)
    if name in _GREEK:
        return f" {_GREEK[name]} "
    if name in _FUNCTIONS:
        return f" {name} "
    return " "


def _flatten_latex(text):
    """Search form of rebuilt math: y_{1} -> y1, \\frac{y_{1}}{y_{2}} -> y1/y2.

    IDP keeps structure in the source text (e^{kt}, not ekt); people type
    "y1(x)", "y1/y2", "cos A", "α". Lexical terms match the flat form; the
    stored text is unchanged.
    """
    text = text.translate(_SCRIPT_DIGITS)
    if "{" not in text and "\\" not in text and "_" not in text and "^" not in text:
        return text
    previous = None
    while previous != text:
        previous, text = text, _LATEX_SCRIPT.sub(r"\1", text)
    text = _LATEX_BARE_SUBSCRIPT.sub(r"\1", text)
    text = _LATEX_BARE_SUPERSCRIPT.sub(r"\1", text)
    text = _LATEX_BLACKBOARD.sub(r" \1 ", text)
    text = _LATEX_GREEK.sub(lambda match: f" {_GREEK[match.group(1)]} ", text)
    previous = None
    while previous != text:
        previous, text = text, _LATEX_FRACTION.sub(_fraction, text)
    return _LATEX_COMMAND.sub(_command, text).replace("{", " ").replace("}", " ")


def terms(text):
    # Preserve accents, chemical subscripts and unit expressions such as m/s².
    return re.findall(r"[^\W_]+(?:[/·^−+\-][^\W_]+)*", normalized(_flatten_latex(text)), re.UNICODE)


def topic_terms(text):
    return set(terms(text)) - _STOP


_CONTEXT_REFERENCE = re.compile(
    r"\b(?:nó|đó|đây|này|ấy|cái này|cái đó|điều này|điều đó|người này|vị này|sự kiện này|"
    r"sau đó|khi đó|ông ấy|bà ấy|anh ấy|chị ấy|cô ấy|họ|người đó|vị đó|"
    r"it|this|that|they|he|she|then|there)\b",
    re.IGNORECASE,
)
_AMBIGUOUS_QUERY = re.compile(
    r"\b(?:điều gì|những gì|lý do|các loại|loại nào|what|which|who|where|when)\b",
    re.IGNORECASE,
)
_GENERIC_REFERENCE = re.compile(
    r"\b(?:bài viết|một sản phẩm|sản phẩm|trang này|điều này|"
    r"các chế độ|các dịch vụ|cách tiếp cận|phương pháp|khu vực pháp lý)\b"
    r"|^(?:còn|thế còn|vậy còn|ngoài ra|bạn)\b"
    r"|\b(?:ai|gì|nào|người|cơ sở|loại)\s+khác\b"
    r"|\b(?:ý em là|ý tôi là|ý mình là|không phải|bước\s+\d+|mục\s+thứ|"
    r"phần\s+thứ|ví dụ trên|công thức trên|giải thích kỹ hơn|nói rõ hơn)\b",
    re.IGNORECASE,
)
_VN_SHORTHAND_SAFE = {
    "ct": "công thức",
    "cthuc": "công thức",
    "cthh": "công thức hóa học",
    "ctct": "công thức cấu tạo",
    "pt": "phương trình",
    "pthh": "phương trình hóa học",
    "bpt": "bất phương trình",
    "hpt": "hệ phương trình",
    "ntn": "như thế nào",
    "vd": "ví dụ",
    "kn": "khái niệm",
    "dn": "định nghĩa",
    "tc": "tính chất",
    "tchh": "tính chất hóa học",
    "tcvl": "tính chất vật lí",
    "kl": "khối lượng",
    "tt": "thể tích",
    "bdt": "bất đẳng thức",
    "lkhh": "liên kết hóa học",
    "sgk": "sách giáo khoa",
    "bt": "bài tập",
    "đl": "định luật",
    "pưhh": "phản ứng hóa học",
    "pư": "phản ứng",
    "đc": "được",
    "dc": "được",
    "ko": "không",
}
_VN_SHORTHAND_BY_SUBJECT = {
    "math": {
        "hs": "hàm số",
        "dt": "diện tích",
        "cv": "chu vi",
        "tg": "tam giác",
        "cm": "chứng minh",
        "đt": "đường thẳng",
        "hcn": "hình chữ nhật",
        "htg": "hình tam giác",
        "gtln": "giá trị lớn nhất",
        "gtnn": "giá trị nhỏ nhất",
        "txđ": "tập xác định",
        "txd": "tập xác định",
    },
    "physics": {
        "tg": "thời gian",
        "vt": "vận tốc",
        "qt": "quãng đường",
        "cđ": "cường độ",
        "hđt": "hiệu điện thế",
    },
    "chemistry": {
        "lk": "liên kết",
        "ntk": "nguyên tử khối",
        "ptk": "phân tử khối",
        "dd": "dung dịch",
        "pu": "phản ứng",
    },
}
_VN_SHORTHAND = {
    **_VN_SHORTHAND_SAFE,
    **{k: v for mapping in _VN_SHORTHAND_BY_SUBJECT.values() for k, v in mapping.items()},
}


def _compile_shorthand_re(mapping: dict[str, str]) -> re.Pattern[str]:
    return re.compile(
        r"\b(" + "|".join(re.escape(k) for k in sorted(mapping, key=len, reverse=True)) + r")\b",
        re.IGNORECASE,
    )


_VN_SHORTHAND_SAFE_RE = _compile_shorthand_re(_VN_SHORTHAND_SAFE)
_VN_SHORTHAND_SUBJECT_RE = {
    subj: _compile_shorthand_re({**_VN_SHORTHAND_SAFE, **mapping})
    for subj, mapping in _VN_SHORTHAND_BY_SUBJECT.items()
}


def _fold_basic(text: str) -> str:
    folded = "".join(
        ch for ch in unicodedata.normalize("NFD", text.casefold()) if unicodedata.category(ch) != "Mn"
    )
    return folded.replace("đ", "d")


_CHEM_CUES = re.compile(
    r"\b(?:nguyên tử|phân tử|nguyen tu|phan tu|mol|hóa trị|hoa tri|axit|acid|bazơ|bazo|base|"
    r"muối|muoi|oxit|oxide|liên kết|lien ket|phản ứng|phan ung|dung dịch|dung dich|"
    r"cthh|ctct|pthh|tchh|lkhh|ntk|ptk|pu|pư|pưhh|chất hóa|chat hoa)\b",
    re.IGNORECASE,
)
_PHYS_CUES = re.compile(
    r"\b(?:vận tốc|van toc|quãng đường|quang duong|chuyển động|chuyen dong|gia tốc|gia toc|"
    r"điện trở|dien tro|định luật ohm|dinh luat ohm|công suất|cong suat|áp suất|ap suat|"
    r"cường độ dòng điện|cuong do dong dien|hiệu điện thế|hieu dien the|tcvl|hđt)\b",
    re.IGNORECASE,
)
_MATH_CUES = re.compile(
    r"(?:\b(?:tam giác|tam giac|vuông|vuong|cạnh|canh|góc|goc|chu vi|diện tích|dien tich|"
    r"đồ thị|do thi|bậc hai|bac hai|bậc nhất|bac nhat|đạo hàm|dao ham|hàm số|ham so|"
    r"đường thẳng|duong thang|hình chữ nhật|hinh chu nhat|bất đẳng thức|bat dang thuc|"
    r"phương trình|phuong trinh|bpt|hpt|bdt|gtln|gtnn|txđ|txd|chứng minh|chung minh)\b"
    r"|\b(?:dt|cm|cv)\s+(?:tg|hcn)\b|\btg\s+(?:cân|can|vuông|vuong|đều|deu)\b|\bhs\s+bậc\b|\bhs\s+bac\b)",
    re.IGNORECASE,
)


def _detect_subject(query: str, subject_hint: str | None = None) -> str | None:
    if isinstance(subject_hint, str) and subject_hint.strip():
        folded_hint = _fold_basic(subject_hint)
        if "khtn" not in folded_hint and "khoa hoc tu nhien" not in folded_hint:
            if any(tok in folded_hint for tok in ("toan", "math", "hinh hoc", "dai so", "giai tich")):
                return "math"
            if any(tok in folded_hint for tok in ("vat li", "vat ly", "physics")):
                return "physics"
            if "hoa hoc" in folded_hint or "chemistry" in folded_hint or re.search(r"\bhoa\b", folded_hint):
                return "chemistry"
    if _CHEM_CUES.search(query) or _CHEM_CUES.search(_fold_basic(query)):
        return "chemistry"
    if _PHYS_CUES.search(query) or _PHYS_CUES.search(_fold_basic(query)):
        return "physics"
    if _MATH_CUES.search(query) or _MATH_CUES.search(_fold_basic(query)):
        return "math"
    return None


def expand_vietnamese_shorthand(query: str, *, subject_hint: str | None = None) -> str:
    """Expand Vietnamese student abbreviations into a secondary probe without mutating saved text."""
    if not isinstance(query, str) or not query.strip():
        return query
    subject = _detect_subject(query, subject_hint)
    if subject and subject in _VN_SHORTHAND_SUBJECT_RE:
        pattern = _VN_SHORTHAND_SUBJECT_RE[subject]
        mapping = {**_VN_SHORTHAND_SAFE, **_VN_SHORTHAND_BY_SUBJECT[subject]}
    else:
        pattern = _VN_SHORTHAND_SAFE_RE
        mapping = _VN_SHORTHAND_SAFE

    def _sub(match: re.Match[str]) -> str:
        key = match.group(1).casefold()
        if key == "cm" and re.search(r"\d\s*$", query[: match.start()]):
            return match.group(0)
        return mapping.get(key, match.group(0))

    return pattern.sub(_sub, query)


def has_anaphoric_reference(query: str) -> bool:
    """Recognize anaphoric reference words while ignoring common adverbials."""
    if not isinstance(query, str):
        return False
    cleaned = re.sub(r"\b(?:gần|tại|ở)\s+đây\b|\bdo\s+đó\b", " ", normalized(query).strip())
    return bool(_CONTEXT_REFERENCE.search(cleaned))


def should_use_context_hint(query: str, context_hint: str) -> bool:
    """Keep conversation context only when it can resolve the current query."""
    if not isinstance(query, str) or not isinstance(context_hint, str):
        return False
    hint = context_hint.strip()
    if not hint:
        return False
    norm_q = normalized(query).strip()
    if has_anaphoric_reference(norm_q) or _GENERIC_REFERENCE.search(norm_q):
        return True
    query_topics = topic_terms(norm_q)
    shared = query_topics & topic_terms(hint)
    if len(query_topics) <= 2:
        return bool(shared)
    return len(shared) >= 2 or bool(shared and _AMBIGUOUS_QUERY.search(norm_q))


_EXERCISE_ALIASES = {"bài", "bài tập", "câu", "câu hỏi", "exercise", "problem", "question"}
_EXPLICIT_EXERCISE_ALIASES = frozenset({"bài tập", "câu", "câu hỏi", "exercise", "problem", "question"})
_PAGE_ANCHOR_LABELS = frozenset({"trang", "page", "slide"})
_UNACCENTED_BANG_PRE_EQ = re.compile(
    r"(?:[0-9)\]}]|(?<![a-zA-Z])[a-zA-Z]|tich|tong|hieu|thuong|gia\s+tri|ket\s+qua|nghiem|"
    r"canh|goc|dien\s+tich|chu\s+vi|the\s+tich|van\s+toc|do\s+dai|he\s+so|ty\s+so|ti\s+so)\s+$",
    re.IGNORECASE,
)


_CHAPTER_ANCHOR_LABELS = frozenset({"chương", "chapter"})
_LESSON_ANCHOR_LABELS = frozenset({"bài", "unit"})
_EXERCISE_ANCHOR_LABELS = frozenset(
    {"bài tập", "câu hỏi", "câu", "exercise", "problem", "question"}
)
_SECTION_ANCHOR_LABELS = frozenset(
    {
        "mục",
        "phần",
        "chủ đề",
        "section",
        "định lý",
        "định nghĩa",
        "tính chất",
        "hệ quả",
        "bổ đề",
        "bảng",
        "ví dụ",
        "hoạt động",
        "example",
        "activity",
        "definition",
        "theorem",
        "lemma",
        "corollary",
        "table",
    }
)


def anchors(text, *, accept_unaccented=False):
    raw_text = unicodedata.normalize("NFC", text)
    text = raw_text.casefold()
    result = {(_LABEL_ALIAS.get(m[1], m[1]), m[2]) for m in _ANCHOR.finditer(text)}
    if accept_unaccented:
        for m in _UNACCENTED_ANCHOR.finditer(text):
            if m[1] == "bang" and _UNACCENTED_BANG_PRE_EQ.search(text[: m.start()]):
                continue
            result.add((_ACCENTED_LABEL[m[1]], m[2]))
    for pat in (_ROMAN_ANCHOR_CASE_MIXED, _ROMAN_ANCHOR_LOWER_CHAPTER):
        for m in pat.finditer(raw_text):
            raw_lbl = m.group(1).casefold()
            if not accept_unaccented and raw_lbl in {"chuong", "phan"}:
                continue
            lbl = _ACCENTED_LABEL.get(raw_lbl, _LABEL_ALIAS.get(raw_lbl, raw_lbl))
            num = _ROMAN_TO_INT.get(m.group(2).casefold())
            if num:
                result.add((lbl, num))
    return result


def extract_structural_anchors(query: str, *, accept_unaccented: bool = True) -> dict:
    """Classify hard structural anchors (`Chương / Bài / Trang / Câu / Mục / Phần`) from a query."""
    all_anchors = anchors(query, accept_unaccented=accept_unaccented) if isinstance(query, str) and query.strip() else set()
    return {
        "chapters": {num for lbl, num in all_anchors if lbl in _CHAPTER_ANCHOR_LABELS},
        "lessons": {num for lbl, num in all_anchors if lbl in _LESSON_ANCHOR_LABELS},
        "pages": {num for lbl, num in all_anchors if lbl in _PAGE_ANCHOR_LABELS},
        "exercises": {num for lbl, num in all_anchors if lbl in _EXERCISE_ANCHOR_LABELS},
        "sections": {num for lbl, num in all_anchors if lbl in _SECTION_ANCHOR_LABELS},
        "all_anchors": all_anchors,
    }


def exercise_anchors(record):
    """Bare practice numbers are task anchors only when the chunker classified them."""
    if record.get("unit_kind") != "exercise":
        return set()
    label = record.get("unit_label", "")
    if record.get("unit_basis") == "numbered_practice_item" and re.fullmatch(r"\d+(?:\.\d+)*", label):
        return {("exercise", label)}
    return {("exercise", number) for name, number in anchors(label)
            if name in _EXERCISE_ALIASES}


def exercise_query_anchors(wanted):
    return {("exercise", number) for name, number in wanted if name in _EXERCISE_ALIASES}


def explicit_exercise_query_anchors(wanted):
    """Exercise anchors excluding ambiguous 'bài' (which often names a lesson)."""
    return {("exercise", number) for name, number in wanted if name in _EXPLICIT_EXERCISE_ALIASES}


@dataclass(frozen=True)
class SearchRequest:
    query: str
    facets: tuple[str, ...] = ()
    context_hint: str = ""
    scope_source_ids: frozenset[str] | None = None
    focus_source_ids: frozenset[str] = frozenset()


def make_plan(
    request,
    *,
    decompose_comparisons=True,
    accent_fallback=False,
    expand_shorthand: bool = False,
    subject_hint: str | None = None,
):
    if not isinstance(request, SearchRequest):
        raise ValueError("SearchRequest required")
    if not isinstance(request.query, str) or not request.query.strip() or len(request.query) > 8192:
        raise ValueError("query must contain 1..8192 characters")
    if not isinstance(request.context_hint, str) or len(request.context_hint) > 2048:
        raise ValueError("context_hint must be a string of at most 2048 characters")
    if not isinstance(request.facets, tuple) or len(request.facets) > 3 or any(
            not isinstance(x, str) or not x.strip() or len(x) > 512 for x in request.facets):
        raise ValueError("at most three nonempty explicit facets required")
    for value in (request.scope_source_ids, request.focus_source_ids):
        if value is not None and (not isinstance(value, frozenset) or any(
                not isinstance(x, str) or not x for x in value)):
            raise ValueError("source scopes must be explicit frozensets of IDs")
    if request.focus_source_ids is None:
        raise ValueError("focus_source_ids must be an explicit frozenset")
    query = unicodedata.normalize("NFC", request.query).strip()
    facets, basis = list(request.facets), "caller_facets" if request.facets else "original_query"
    match = _COMPARE.fullmatch(query) if decompose_comparisons and not facets else None
    if match and all(1 <= len(x.strip()) <= 120 for x in match.groups()):
        facets, basis = [x.strip() for x in match.groups()], "simple_explicit_comparison"
    base_queries = [query]
    if expand_shorthand:
        expanded = expand_vietnamese_shorthand(query, subject_hint=subject_hint)
        if expanded != query:
            base_queries.append(expanded)
    raw_queries = list(dict.fromkeys(base_queries + facets))
    query_anchors = [sorted(anchors(value, accept_unaccented=accent_fallback)) for value in raw_queries]
    if request.context_hint.strip():
        hint = unicodedata.normalize("NFC", request.context_hint).strip()
        hint_cf = hint.casefold()
        queries = [
            x
            if (x.casefold() == hint_cf or hint_cf in x.casefold())
            else f"{hint}\n{x}"
            for x in raw_queries
        ]
    else:
        queries = list(raw_queries)
    return {"version": PLAN_VERSION, "queries": queries, "raw_queries": raw_queries,
        "facets": facets, "basis": basis,
        "anchors": query_anchors[0], "query_anchors": query_anchors,
        "has_context_hint": bool(request.context_hint.strip()),
        "claims_semantic_understanding": False}


def _normalized_facet_tokens(tokens, *, fold_accents=False):
    from .retrieval_lexical import _FOLDED_IY_MAP, accent_fold, normalize_vi_orthography

    normalized_tokens = [normalize_vi_orthography(t) for t in tokens]
    if not fold_accents:
        return set(normalized_tokens)
    return {
        _FOLDED_IY_MAP.get(folded, folded)
        for t in normalized_tokens
        if (folded := accent_fold(t))
    }


def facet_supported(facet, records, *, fold_accents=False):
    """Lexical topic mention only, NOT sufficient evidence or answerability."""
    wanted = _normalized_facet_tokens(topic_terms(facet), fold_accents=fold_accents)
    return bool(wanted) and any(
        wanted <= _normalized_facet_tokens(terms(r["text"]), fold_accents=fold_accents)
        for r in records
    )
