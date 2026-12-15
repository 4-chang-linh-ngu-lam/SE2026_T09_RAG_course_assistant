"""Bounded arithmetic evaluator for model-written expressions (§5.6).

Never ``eval``/``sympy.parse_expr`` a model string. This walks a Python AST and
accepts only numeric literals, + - * / // % **, unary signs, the constants
``pi``/``e`` and a whitelist of math functions, with size and magnitude limits.
"""
from __future__ import annotations

import ast
import math
import re

MAX_EXPRESSION_CHARS = 200
MAX_NODES = 64
MAX_ABS = 1e15
MAX_EXPONENT = 64

def _require_int(value: float, code: str = "integer_required") -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MathError(code)
    fval = float(value)
    if not math.isfinite(fval) or not fval.is_integer():
        raise MathError(code)
    return int(fval)


def _safe_factorial(n: float) -> float:
    iv = _require_int(n, "factorial_integer_required")
    if not 0 <= iv <= 170:
        raise MathError("factorial_out_of_range")
    return _check(math.factorial(iv))


def _safe_gcd(a: float, b: float) -> float:
    return _check(math.gcd(_require_int(a, "gcd_integer_required"), _require_int(b, "gcd_integer_required")))


def _safe_lcm(a: float, b: float) -> float:
    return _check(math.lcm(_require_int(a, "lcm_integer_required"), _require_int(b, "lcm_integer_required")))


def _pct_change(old: float, new: float) -> float:
    if old == 0:
        raise MathError("zero base")
    return _check(((new - old) / old) * 100.0)


_FUNCTIONS = {
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "log": math.log,
    "ln": math.log,
    "log10": math.log10,
    "log2": math.log2,
    "exp": math.exp,
    "abs": abs,
    "floor": math.floor,
    "ceil": math.ceil,
    "radians": math.radians,
    "degrees": math.degrees,
    "round": round,
    "factorial": _safe_factorial,
    "gcd": _safe_gcd,
    "lcm": _safe_lcm,
    "pct_change": _pct_change,
    "min": min,
    "max": max,
}
_TWO_ARG_REQUIRED = frozenset({"gcd", "lcm", "pct_change", "min", "max"})
_MULTI_ARG_FUNCTIONS = _TWO_ARG_REQUIRED | {"log", "round"}
_CONSTANTS = {"pi": math.pi, "e": math.e}
_BINARY = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow)
_DECIMAL_COMMA = re.compile(r"(?<=\d),(?=\d)")
MAX_LATEX_CHARS = 300

_PLAIN_NUM_RE = re.compile(r"(?<![\w.,])[-−]?\d+(?:[.,]\d+)*(?:\s?\\?%)?")
_MATH_SPAN_RE = re.compile(
    r"\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|"
    r"(?<!\\)\$(?!\$)((?:\\.|[^$\\\n])+?)\$"
)
_LATEX_FRAC_CMD_RE = re.compile(r"\\(?:d|t|c)?frac(?![A-Za-z])")
_LATEX_SQRT_CMD_RE = re.compile(r"\\sqrt(?![A-Za-z])")
_LATEX_STRIP_CMD_RE = re.compile(
    r"\\(?:left|right|displaystyle|textstyle|scriptstyle|Bigl|Bigr|Big|Bigg|bigl|bigr|big|bigg|quad|qquad|[,;!:])(?![A-Za-z])"
)
_LATEX_DECIMAL_COMMA_RE = re.compile(r"(?<=\d)\s*\{\s*,\s*\}\s*(?=\d)")
_LATEX_PCT_RE = re.compile(r"(?<=[\d)\s])\\?%")
_LATEX_TEXT_WRAPPER_RE = re.compile(r"(?:\\[,;:!\s]|~)*\\(?:text|mathrm|mathbf|mathsf|mathit|textbf|operatorname)\s*\{([^{}]*)\}")
_DEGREE_SUFFIX_RE = re.compile(r"(?:\^\s*\{\s*\\circ\s*\}|\\circ(?![A-Za-z])|°\s*[CFK]?)\s*$")
_PLAIN_UNIT_SUFFIX_RE = re.compile(
    r"(?:\s+(?:km/h|m/s(?:\^2)?|g/mol|kg/m\^3|g/cm\^3|cm\^?[23]?|dm\^?[23]?|mm\^?[23]?|m\^?[23]?|"
    r"km|kg|mg|mmol|mol|lít|lit|ml|mL|giờ|gio|phút|phut|giây|min|rad|độ|do|đvC|amu|"
    r"Hz|Pa|atm|bar|N|J|W|V|A|K|L|h|s|g|m|l))+\s*$"
)
_IMPLICIT_NUM_MULT_RE = re.compile(
    r"(?<![A-Za-z0-9_])(\d+(?:\.\d+)?)\s*(?=(?:pi\b|sqrt\b|sin\b|cos\b|tan\b|asin\b|acos\b|atan\b|ln\b|log\b|exp\b|abs\b|\())"
)
_IMPLICIT_CLOSE_PAREN_MULT_RE = re.compile(
    r"(\))\s*(?=(?:\d|pi\b|sqrt\b|sin\b|cos\b|tan\b|asin\b|acos\b|atan\b|ln\b|log\b|exp\b|abs\b|\())"
)
_IMPLICIT_PI_MULT_RE = re.compile(r"\b(pi)\s*(?=(?:\d|\())")
_STANDALONE_LATEX_EXPR_RE = re.compile(
    r"[-−]?\s*\\(?:(?:d|t|c)?frac|sqrt)(?:(?:\s*\[[^\]]+\])|\s*\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}){1,2}"
)
_SIMPLE_SLASH_FRAC_RE = re.compile(
    r"(?<![A-Za-z0-9_./])([-−]?\d+(?:[.,]\d+)?)\s*/\s*(\d+(?:[.,]\d+)?)(?![A-Za-z0-9_./])"
)



class MathError(ValueError):
    code = "invalid_expression"


def _replace_decimal_commas(text: str) -> str:
    comma_counts: dict[int, int] = {}
    paren_stack: list[tuple[int, str, int]] = []
    for idx, ch in enumerate(text):
        if ch == "(":
            pos = idx - 1
            while pos >= 0 and text[pos].isspace():
                pos -= 1
            end = pos + 1
            while pos >= 0 and (text[pos].isalnum() or text[pos] == "_"):
                pos -= 1
            func_name = text[pos + 1 : end]
            paren_stack.append((idx, func_name, 0))
        elif ch == "," and paren_stack:
            open_idx, func_name, count = paren_stack[-1]
            paren_stack[-1] = (open_idx, func_name, count + 1)
        elif ch == ")" and paren_stack:
            open_idx, _func_name, count = paren_stack.pop()
            comma_counts[open_idx] = count

    buf = list(text)
    call_stack: list[tuple[int, str]] = []
    for idx, ch in enumerate(text):
        if ch == "(":
            pos = idx - 1
            while pos >= 0 and text[pos].isspace():
                pos -= 1
            end = pos + 1
            while pos >= 0 and (text[pos].isalnum() or text[pos] == "_"):
                pos -= 1
            call_stack.append((idx, text[pos + 1 : end]))
        elif ch == ")" and call_stack:
            call_stack.pop()
        elif ch == ",":
            if idx == 0 or idx + 1 >= len(text) or not (text[idx - 1].isdigit() and text[idx + 1].isdigit()):
                continue
            left = idx - 1
            while left >= 0 and buf[left].isdigit():
                left -= 1
            if left >= 0 and buf[left] == ".":
                continue
            right = idx + 1
            while right < len(buf) and buf[right].isdigit():
                right += 1
            if right < len(buf) and buf[right] == ".":
                continue
            if call_stack:
                open_idx, func_name = call_stack[-1]
                if func_name in _MULTI_ARG_FUNCTIONS and comma_counts.get(open_idx, 0) <= 1:
                    continue
            buf[idx] = "."
    return "".join(buf)


def normalise_expression(text: str) -> str:
    text = (text.replace("×", "*").replace("·", "*").replace("÷", "/").replace("−", "-")
            .replace("^", "**").replace("√", "sqrt").replace("π", "pi"))
    return _replace_decimal_commas(text)


def _normalize_number_text(text) -> str:
    """Normalise Vietnamese/English decimal and thousands formatting into standard float text."""
    raw = str(text).strip().replace("−", "-").replace("\u00a0", "").replace(" ", "")
    if re.fullmatch(r"-?[1-9]\d{0,2}(\.\d{3})+,\d+", raw):      # 1.000.000,5 or 1.000,5
        return raw.replace(".", "").replace(",", ".")
    if re.fullmatch(r"-?[1-9]\d{0,2}(\.\d{3}){2,}", raw):         # 1.000.000 (unambiguous >=2 groups)
        return raw.replace(".", "")
    if re.fullmatch(r"-?[1-9]\d{0,2}(,\d{3})+\.\d+", raw):       # 1,000.5 or 1,000,000.5
        return raw.replace(",", "")
    if re.fullmatch(r"-?[1-9]\d{0,2}(,\d{3}){2,}", raw):         # 1,000,000 (unambiguous >=2 groups)
        return raw.replace(",", "")
    if re.fullmatch(r"-?\d+,\d+([eE][+-]?\d+)?", raw):           # 3,5 or 0,125
        return raw.replace(",", ".")
    return raw


def parse_number(text) -> float:
    """Parse a numeric answer written either way ("3,5" or "3.5"; "1 000")."""
    if isinstance(text, bool):
        raise MathError("not a number")
    if isinstance(text, (int, float)):
        value = float(text)
    else:
        raw = _normalize_number_text(text)
        if not re.fullmatch(r"-?\d+(\.\d+)?([eE][+-]?\d+)?", raw):
            raise MathError("not a number")
        value = float(raw)
    if not math.isfinite(value):
        raise MathError("not finite")
    return value


def has_operation(expression: str) -> bool:
    """Return whether ``expression`` evaluates a binary operator or math function (not a bare literal)."""
    if not isinstance(expression, str) or not expression.strip() or len(expression) > MAX_EXPRESSION_CHARS:
        return False
    try:
        tree = ast.parse(normalise_expression(expression), mode="eval")
    except SyntaxError:
        return False
    return any(isinstance(node, (ast.BinOp, ast.Call)) for node in ast.walk(tree))


def evaluate(expression: str) -> float:
    if not isinstance(expression, str) or not expression.strip() or len(expression) > MAX_EXPRESSION_CHARS:
        raise MathError("expression length")
    try:
        tree = ast.parse(normalise_expression(expression), mode="eval")
    except SyntaxError:
        raise MathError("syntax") from None
    if sum(1 for _ in ast.walk(tree)) > MAX_NODES:
        raise MathError("expression too large")
    return _check(_eval(tree.body))


def _check(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MathError("non-numeric")
    value = float(value)
    if not math.isfinite(value) or abs(value) > MAX_ABS:
        raise MathError("out of range")
    return value


def _eval(node):
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return _check(node.value)
    if isinstance(node, ast.Name) and node.id in _CONSTANTS:
        return _CONSTANTS[node.id]
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        value = _eval(node.operand)
        return value if isinstance(node.op, ast.UAdd) else -value
    if isinstance(node, ast.BinOp) and isinstance(node.op, _BINARY):
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and (abs(right) > MAX_EXPONENT or abs(left) > MAX_ABS):
            raise MathError("exponent too large")
        try:
            result = {ast.Add: lambda: left + right, ast.Sub: lambda: left - right,
                      ast.Mult: lambda: left * right, ast.Div: lambda: left / right,
                      ast.FloorDiv: lambda: left // right, ast.Mod: lambda: left % right,
                      ast.Pow: lambda: left ** right}[type(node.op)]()
        except (ZeroDivisionError, OverflowError, ValueError):
            raise MathError("arithmetic error") from None
        if isinstance(result, complex):
            raise MathError("complex result")
        return _check(result)
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCTIONS
            and not node.keywords and 1 <= len(node.args) <= 2):
        fname = node.func.id
        args = [_eval(a) for a in node.args]
        if len(args) == 2 and fname not in _MULTI_ARG_FUNCTIONS:
            raise MathError("arity")
        if len(args) == 1 and fname in _TWO_ARG_REQUIRED:
            raise MathError("arity")
        try:
            return _check(_FUNCTIONS[fname](*([args[0], int(args[1])] if fname == "round" and len(args) == 2 else args)))
        except MathError:
            raise
        except (ValueError, OverflowError, ZeroDivisionError):
            raise MathError("domain error") from None
    raise MathError(f"forbidden syntax: {type(node).__name__}")


def close(a: float, b: float, tolerance: float = 0.0) -> bool:
    """Absolute tolerance when given, else a tight relative comparison."""
    if tolerance > 0:
        return abs(a - b) <= tolerance + 1e-12
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)


def solve_quadratic(a: float, b: float, c: float) -> tuple[float, ...]:
    """Solve a*x^2 + b*x + c = 0 deterministically for real roots sorted ascending."""
    ca, cb, cc = _check(a), _check(b), _check(c)
    if ca == 0.0:
        raise MathError("a cannot be zero")
    disc = cb * cb - 4.0 * ca * cc
    if disc < -1e-12:
        return ()
    if disc <= 1e-12:
        return (_check(-cb / (2.0 * ca)),)
    sq = math.sqrt(disc)
    r1 = _check((-cb - sq) / (2.0 * ca))
    r2 = _check((-cb + sq) / (2.0 * ca))
    return tuple(sorted((r1, r2)))


def verify_computation_claim(
    expression: str,
    claimed_value: str | float,
    *,
    rel_tol: float = 1e-6,
) -> dict[str, object]:
    """Verify a claimed numerical value against AST-only evaluation (fail-closed on MathError)."""
    try:
        computed = evaluate(expression)
        claimed = parse_number(claimed_value)
    except MathError as exc:
        return {"ok": False, "computed": None, "claimed": None, "error": str(exc)}
    tol = max(abs(computed) * rel_tol, 1e-9)
    matched = close(computed, claimed, tol)
    return {
        "ok": matched,
        "computed": computed,
        "claimed": claimed,
        "error": None if matched else "mismatch",
    }


def _extract_brace_group(text: str, pos: int) -> tuple[str, int] | None:
    """Return ``(content, next_index)`` for a balanced ``{...}`` group at ``pos``."""
    n = len(text)
    while pos < n and text[pos].isspace():
        pos += 1
    if pos >= n or text[pos] != "{":
        return None
    depth = 0
    start = pos + 1
    i = pos
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i], i + 1
        i += 1
    return None


def _extract_tex_arg(text: str, pos: int) -> tuple[str, int] | None:
    """Extract a ``{...}`` group or single-char TeX argument (e.g. ``\\frac12``)."""
    group = _extract_brace_group(text, pos)
    if group is not None:
        return group
    n = len(text)
    while pos < n and text[pos].isspace():
        pos += 1
    if pos < n and (text[pos].isdigit() or text[pos] in "exy"):
        return text[pos], pos + 1
    return None


def _rewrite_fracs(text: str) -> str:
    s = text
    for _ in range(8):
        match = _LATEX_FRAC_CMD_RE.search(s)
        if match is None:
            break
        num_arg = _extract_tex_arg(s, match.end())
        if num_arg is None:
            break
        num, pos1 = num_arg
        den_arg = _extract_tex_arg(s, pos1)
        if den_arg is None:
            break
        den, pos2 = den_arg
        s = f"{s[:match.start()]}(({num})/({den})){s[pos2:]}"
    return s


def _rewrite_sqrts(text: str) -> str:
    s = text
    for _ in range(8):
        match = _LATEX_SQRT_CMD_RE.search(s)
        if match is None:
            break
        pos = match.end()
        while pos < len(s) and s[pos].isspace():
            pos += 1
        root: str | None = None
        if pos < len(s) and s[pos] == "[":
            end_bracket = s.find("]", pos + 1)
            if end_bracket == -1:
                break
            root = s[pos + 1 : end_bracket].strip()
            pos = end_bracket + 1
        body_arg = _extract_tex_arg(s, pos)
        if body_arg is None:
            break
        body, pos2 = body_arg
        repl = f"(({body})**(1/({root})))" if root else f"(sqrt({body}))"
        s = f"{s[:match.start()]}{repl}{s[pos2:]}"
    return s


def _rewrite_brace_exponents(text: str) -> str:
    s = text
    for _ in range(8):
        idx = s.find("^")
        while idx != -1:
            if idx + 1 < len(s) and s[idx + 1] == "^":
                idx = s.find("^", idx + 2)
                continue
            group = _extract_brace_group(s, idx + 1)
            if group is not None:
                exp, end_pos = group
                s = f"{s[:idx]}**({exp}){s[end_pos:]}"
                break
            idx = s.find("^", idx + 1)
        else:
            break
    return s


def normalize_latex_numeric(expr: str) -> str:
    """Convert bounded LaTeX numeric/arithmetic notation into a ``safe_math`` expression."""
    if not isinstance(expr, str):
        raise MathError("not a string")
    s = expr.strip()
    if not s or len(s) > MAX_LATEX_CHARS:
        raise MathError("expression length")
    s = (
        s.replace("$$", " ")
        .replace(r"\[", " ")
        .replace(r"\]", " ")
        .replace(r"\(", " ")
        .replace(r"\)", " ")
        .replace("$", " ")
        .replace("–", "-")
        .replace("—", "-")
        .replace("−", "-")
    )
    s = _LATEX_STRIP_CMD_RE.sub(" ", s)
    s = _LATEX_DECIMAL_COMMA_RE.sub(".", s)
    s = re.sub(r"\\(?:cdot|times|ast)(?![A-Za-z])", "*", s)
    s = re.sub(r"\\div(?![A-Za-z])", "/", s)
    s = re.sub(r"\\arcsin(?![A-Za-z])", "asin", s)
    s = re.sub(r"\\arccos(?![A-Za-z])", "acos", s)
    s = re.sub(r"\\arctan(?![A-Za-z])", "atan", s)
    s = re.sub(r"\\(sin|cos|tan|ln|exp)(?![A-Za-z])", r"\1", s)
    s = re.sub(r"\\pi(?![A-Za-z])", "pi", s)
    s = _rewrite_fracs(s)
    s = _rewrite_sqrts(s)
    s = _rewrite_brace_exponents(s)
    s = s.replace("{", "(").replace("}", ")")
    s = _LATEX_PCT_RE.sub("/100", s)
    s = normalise_expression(s)
    s = _IMPLICIT_NUM_MULT_RE.sub(r"\1*", s)
    s = _IMPLICIT_CLOSE_PAREN_MULT_RE.sub(r"\1*", s)
    s = _IMPLICIT_PI_MULT_RE.sub(r"\1*", s)
    return " ".join(s.split())


def _append_unique_float(out: list[float], val: float) -> None:
    if not math.isfinite(val):
        return
    if not any(math.isclose(val, prev, rel_tol=1e-12, abs_tol=1e-12) for prev in out):
        out.append(float(val))


def _strip_piece_wrappers(piece: str) -> str:
    cleaned = _LATEX_TEXT_WRAPPER_RE.sub(" ", piece)
    cleaned = _DEGREE_SUFFIX_RE.sub("", cleaned)
    cleaned = _PLAIN_UNIT_SUFFIX_RE.sub("", cleaned)
    return cleaned.strip()


def _try_eval_latex_piece(piece: str, out: list[float]) -> bool:
    raw = piece.strip()
    if not raw:
        return False
    has_pct = "%" in raw
    stripped = _strip_piece_wrappers(raw)
    if not stripped:
        return False
    for variant in (stripped, stripped.rstrip(".,;:!?")):
        if not variant:
            continue
        try:
            norm = normalize_latex_numeric(variant)
            val = evaluate(norm)
        except MathError:
            continue
        _append_unique_float(out, val)
        if has_pct and abs(val) <= 100.0:
            # Allow both decimal form (0.25) and percent-magnitude (25) when `%` was written.
            pct_val = val * 100.0
            if math.isfinite(pct_val):
                _append_unique_float(out, pct_val)
        return True
    return False


def _collect_plain_numbers(text: str, out: list[float]) -> None:
    for match in _PLAIN_NUM_RE.finditer(text):
        tok = match.group(0)
        is_pct = tok.endswith("%")
        num_str = tok.rstrip("%").rstrip("\\").strip()
        try:
            val = parse_number(num_str)
        except MathError:
            continue
        _append_unique_float(out, val)
        if is_pct:
            _append_unique_float(out, val / 100.0)


def extract_numeric_candidates(text: str) -> list[float]:
    """Extract numeric values and evaluated LaTeX/fraction constants from text."""
    if not isinstance(text, str) or not text.strip():
        return []
    out: list[float] = []
    plain_spans: list[tuple[int, int]] = []

    for match in _MATH_SPAN_RE.finditer(text):
        plain_spans.append((match.start(), match.end()))
        body = next((g for g in match.groups() if g is not None), "")
        if not body:
            continue
        # Split multi-value answers like `x_1 = 2; x_2 = \frac{1}{2}` without breaking `5,85`.
        chunk = _LATEX_TEXT_WRAPPER_RE.sub(
            lambda m: " ; " if re.search(r"\b(?:và|hoặc|hay|or|and)\b", m.group(1), re.IGNORECASE) else " ",
            body,
        )
        chunk = re.sub(r"\\approx|\\simeq|\\equiv", "=", chunk)
        for segment in re.split(r"[;=]|,\s+", chunk):
            if _try_eval_latex_piece(segment, out):
                continue
            masked_seg = segment
            for sub_match in _STANDALONE_LATEX_EXPR_RE.finditer(segment):
                sub = sub_match.group(0)
                if _try_eval_latex_piece(sub, out):
                    masked_seg = masked_seg.replace(sub, " ", 1)
            _collect_plain_numbers(masked_seg, out)

    buf: list[str] = []
    cursor = 0
    for a, b in plain_spans:
        buf.append(text[cursor:a])
        buf.append(" ")
        cursor = b
    buf.append(text[cursor:])
    outside = "".join(buf)

    for sub_match in _STANDALONE_LATEX_EXPR_RE.finditer(outside):
        sub = sub_match.group(0)
        if _try_eval_latex_piece(sub, out):
            outside = outside.replace(sub, " ", 1)

    for frac_match in _SIMPLE_SLASH_FRAC_RE.finditer(outside):
        num_str, den_str = frac_match.group(1), frac_match.group(2)
        try:
            val = evaluate(f"{parse_number(num_str)}/{parse_number(den_str)}")
        except MathError:
            continue
        _append_unique_float(out, val)
        outside = outside.replace(frac_match.group(0), " ", 1)

    _collect_plain_numbers(outside, out)
    return out


def extract_computation_operands(comp: str) -> list[float]:
    """Extract operand constants inside a computation expression (without evaluating whole sums)."""
    if not isinstance(comp, str) or not comp.strip():
        return []
    out: list[float] = []
    _collect_plain_numbers(comp, out)
    for sub in _STANDALONE_LATEX_EXPR_RE.findall(comp):
        _try_eval_latex_piece(sub, out)
    try:
        norm = normalize_latex_numeric(comp)
    except MathError:
        return out
    _collect_plain_numbers(norm, out)
    return out

