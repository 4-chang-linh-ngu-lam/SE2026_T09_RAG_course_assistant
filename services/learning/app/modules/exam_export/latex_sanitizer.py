"""Strict math-aware LaTeX tokenizer and sanitizer preventing TeX injection."""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Literal

from app.modules.exam_export.font_coverage import in_symbol_font, in_text_font, is_measured
from app.modules.exam_export.visual_contract import VISUAL_KINDS, validate_visual_block

TokenKind = Literal["text", "math", "display_math"]

_COMMAND_RE = re.compile(r"\\([A-Za-z]+[0-9]*|[^A-Za-z\s]|\s)")
_ENV_TAG_RE = re.compile(r"\\(begin|end)\s*\{([^{}]+)\}")

# One allowlist for the whole exam pipeline: the AI quiz checks read a byte-identical
# copy (services/rag/generation/contracts/latex_allowlist.json), so an item the AI
# accepts never fails this sanitizer at export time.
ALLOWLIST_PATH = Path(__file__).resolve().parent / "latex_allowlist.json"
_ALLOWLIST = json.loads(ALLOWLIST_PATH.read_text(encoding="utf-8"))
ALLOWLIST_VERSION: str = _ALLOWLIST["version"]
FORBIDDEN_TEX_COMMANDS: frozenset[str] = frozenset(_ALLOWLIST["forbidden_commands"])
ALLOWED_MATH_ENVS: frozenset[str] = frozenset(_ALLOWLIST["math_environments"])
ALLOWED_MATH_COMMANDS: frozenset[str] = frozenset(_ALLOWLIST["math_commands"])


class LatexSanitizationError(ValueError):
    def __init__(
        self,
        detail: str,
        *,
        question_id: str = "",
        field: str = "",
        offending_token: str = "",
    ) -> None:
        self.detail = detail
        self.question_id = question_id
        self.field = field
        self.offending_token = offending_token
        prefix = f"[{question_id}:{field}] " if (question_id or field) else ""
        super().__init__(f"{prefix}{detail}")


def _check_control_chars(text: str, *, question_id: str = "", field: str = "") -> None:
    for ch in text:
        code = ord(ch)
        if code < 32 and ch not in {"\n", "\r", "\t"}:
            raise LatexSanitizationError(
                detail="Chứa ký tự điều khiển không hợp lệ.",
                question_id=question_id,
                field=field,
                offending_token=f"0x{code:02x}",
            )


def _is_escaped_at(text: str, index: int) -> bool:
    backslashes = 0
    pos = index - 1
    while pos >= 0 and text[pos] == "\\":
        backslashes += 1
        pos -= 1
    return (backslashes % 2) == 1


def tokenize_math_text(
    text: str, *, question_id: str = "", field: str = ""
) -> list[tuple[TokenKind, str]]:
    """Split text into UTF-8 text tokens and inline/display math tokens."""
    _check_control_chars(text, question_id=question_id, field=field)
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    tokens: list[tuple[TokenKind, str]] = []
    buf: list[str] = []
    i = 0
    n = len(normalized)

    while i < n:
        ch = normalized[i]
        # Escaped dollar sign in text mode stays literal dollar text.
        if ch == "\\" and i + 1 < n and normalized[i + 1] == "$":
            buf.append("\\$")
            i += 2
            continue

        # Display math: $$...$$
        if normalized.startswith("$$", i):
            if buf:
                tokens.append(("text", "".join(buf)))
                buf.clear()
            i += 2
            end = -1
            pos = i
            while pos < n:
                if normalized.startswith("$$", pos) and not _is_escaped_at(normalized, pos):
                    end = pos
                    break
                pos += 1
            if end < 0:
                raise LatexSanitizationError(
                    detail="Thiếu dấu đóng $$ cho công thức trình bày.",
                    question_id=question_id,
                    field=field,
                    offending_token="$$",
                )
            tokens.append(("display_math", normalized[i:end]))
            i = end + 2
            continue

        # Display math: \[...\]
        if normalized.startswith("\\[", i) and not _is_escaped_at(normalized, i):
            if buf:
                tokens.append(("text", "".join(buf)))
                buf.clear()
            i += 2
            end = -1
            pos = i
            while pos < n:
                if normalized.startswith("\\]", pos) and not _is_escaped_at(normalized, pos):
                    end = pos
                    break
                pos += 1
            if end < 0:
                raise LatexSanitizationError(
                    detail="Thiếu dấu đóng \\] cho công thức trình bày.",
                    question_id=question_id,
                    field=field,
                    offending_token="\\[",
                )
            tokens.append(("display_math", normalized[i:end]))
            i = end + 2
            continue

        # Inline math: \(...\)
        if normalized.startswith("\\(", i) and not _is_escaped_at(normalized, i):
            if buf:
                tokens.append(("text", "".join(buf)))
                buf.clear()
            i += 2
            end = -1
            pos = i
            while pos < n:
                if normalized.startswith("\\)", pos) and not _is_escaped_at(normalized, pos):
                    end = pos
                    break
                pos += 1
            if end < 0:
                raise LatexSanitizationError(
                    detail="Thiếu dấu đóng \\) cho công thức nội tuyến.",
                    question_id=question_id,
                    field=field,
                    offending_token="\\(",
                )
            tokens.append(("math", normalized[i:end]))
            i = end + 2
            continue

        # Inline math: $...$
        if ch == "$":
            if buf:
                tokens.append(("text", "".join(buf)))
                buf.clear()
            i += 1
            end = -1
            pos = i
            while pos < n:
                if normalized[pos] == "$" and not _is_escaped_at(normalized, pos):
                    if normalized.startswith("$$", pos):
                        raise LatexSanitizationError(
                            detail="Dấu $ và $$ bị lồng nhau không hợp lệ.",
                            question_id=question_id,
                            field=field,
                            offending_token="$$",
                        )
                    end = pos
                    break
                pos += 1
            if end < 0:
                raise LatexSanitizationError(
                    detail="Thiếu dấu đóng $ cho công thức toán.",
                    question_id=question_id,
                    field=field,
                    offending_token="$",
                )
            tokens.append(("math", normalized[i:end]))
            i = end + 1
            continue

        buf.append(ch)
        i += 1

    if buf:
        tokens.append(("text", "".join(buf)))
    return tokens


def escape_latex_text(text: str, *, preserve_newlines: bool = True) -> str:
    """Escape special LaTeX characters in UTF-8 text while preserving boundary spacing.

    Every character the text font cannot print is rewritten (see ``text_glyph``), so
    no text path (questions, sources, headers, answer keys) can print a blank.
    """
    normalized = unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))
    out: list[str] = []
    i = 0
    n = len(normalized)
    while i < n:
        ch = normalized[i]
        if ch == "\\" and i + 1 < n and normalized[i + 1] == "$":
            out.append("\\$")
            i += 2
            continue
        if ch == "\\":
            out.append("\\textbackslash{}")
        elif ch == "{":
            out.append("\\{")
        elif ch == "}":
            out.append("\\}")
        elif ch == "%":
            out.append("\\%")
        elif ch == "#":
            out.append("\\#")
        elif ch == "&":
            out.append("\\&")
        elif ch == "$":
            out.append("\\$")
        elif ch == "_":
            out.append("\\_")
        elif ch == "^":
            out.append("\\textasciicircum{}")
        elif ch == "~":
            out.append("\\textasciitilde{}")
        elif (run := _SCRIPT_RUN_RE.match(normalized, i)) and not all(in_text_font(c) for c in run.group(0)):
            # "x⁻¹" → x$^{-1}$; a run the text font prints whole (e.g. "²") stays as is.
            out.append("$" + _script_group(run.group(0)) + "$")
            i = run.end()
            continue
        else:
            out.append(text_glyph(ch))
        i += 1

    escaped = "".join(out)
    if not preserve_newlines:
        return re.sub(r"[ \t]*\n+[ \t]*", " ", escaped)
    escaped = re.sub(r"[ \t]*\n(?:[ \t]*\n)+[ \t]*", "\n\n", escaped)
    return re.sub(r"(?<!\n)\n(?!\n)", "\n\n", escaped)


def _check_balanced_braces(expr: str, *, question_id: str = "", field: str = "") -> None:
    depth = 0
    i = 0
    n = len(expr)
    while i < n:
        ch = expr[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                raise LatexSanitizationError(
                    detail="Dư dấu đóng ngoặc nhọn '}' trong công thức.",
                    question_id=question_id,
                    field=field,
                    offending_token="}",
                )
        i += 1
    if depth != 0:
        raise LatexSanitizationError(
            detail="Thiếu dấu đóng ngoặc nhọn '}' trong công thức.",
            question_id=question_id,
            field=field,
            offending_token="{",
        )


def validate_math_expression(expr: str, *, question_id: str = "", field: str = "") -> str:
    """Validate a single math token against strict TeX command/env allowlists."""
    stripped = expr.strip()
    if not stripped:
        raise LatexSanitizationError(
            detail="Công thức toán học không được để trống.",
            question_id=question_id,
            field=field,
            offending_token="$ $",
        )
    if "^^" in stripped:
        raise LatexSanitizationError(
            detail="Ký hiệu '^^' không được phép trong công thức.",
            question_id=question_id,
            field=field,
            offending_token="^^",
        )

    for idx, ch in enumerate(stripped):
        if ch in {"%", "#"} and not _is_escaped_at(stripped, idx):
            raise LatexSanitizationError(
                detail=f"Ký tự '{ch}' trong công thức cần được viết dạng '\\{ch}'.",
                question_id=question_id,
                field=field,
                offending_token=ch,
            )

    _check_balanced_braces(stripped, question_id=question_id, field=field)

    left_right_balance = 0
    for match in _COMMAND_RE.finditer(stripped):
        raw_cmd = match.group(1)
        cmd = raw_cmd.rstrip("*") if len(raw_cmd) > 1 else raw_cmd
        lower_cmd = cmd.lower()
        if lower_cmd in FORBIDDEN_TEX_COMMANDS or raw_cmd.lower() in FORBIDDEN_TEX_COMMANDS:
            raise LatexSanitizationError(
                detail=f"Lệnh LaTeX bị cấm vì lý do bảo mật: \\{raw_cmd}.",
                question_id=question_id,
                field=field,
                offending_token=f"\\{raw_cmd}",
            )
        if cmd not in ALLOWED_MATH_COMMANDS:
            raise LatexSanitizationError(
                detail=f"Lệnh '\\{raw_cmd}' không nằm trong danh sách được hỗ trợ.",
                question_id=question_id,
                field=field,
                offending_token=f"\\{raw_cmd}",
            )
        if cmd == "left":
            left_right_balance += 1
        elif cmd == "right":
            left_right_balance -= 1
            if left_right_balance < 0:
                raise LatexSanitizationError(
                    detail="Thừa lệnh \\right so với \\left.",
                    question_id=question_id,
                    field=field,
                    offending_token="\\right",
                )

    if left_right_balance != 0:
        raise LatexSanitizationError(
            detail="Cặp \\left ... \\right chưa cân bằng.",
            question_id=question_id,
            field=field,
            offending_token="\\left",
        )

    env_stack: list[str] = []
    env_matches = list(_ENV_TAG_RE.finditer(stripped))
    for match in env_matches:
        tag_kind, env_name = match.group(1), match.group(2).strip()
        if env_name not in ALLOWED_MATH_ENVS:
            raise LatexSanitizationError(
                detail=f"Môi trường toán '\\{tag_kind}{{{env_name}}}' không được hỗ trợ.",
                question_id=question_id,
                field=field,
                offending_token=env_name,
            )
        if tag_kind == "begin":
            env_stack.append(env_name)
        else:
            if not env_stack or env_stack[-1] != env_name:
                raise LatexSanitizationError(
                    detail=f"Môi trường \\end{{{env_name}}} không khớp với \\begin.",
                    question_id=question_id,
                    field=field,
                    offending_token=env_name,
                )
            env_stack.pop()
    if env_stack:
        raise LatexSanitizationError(
            detail=f"Thiếu \\end{{{env_stack[-1]}}} cho môi trường toán.",
            question_id=question_id,
            field=field,
            offending_token=env_stack[-1],
        )

    env_idx = 0
    depth = 0
    for idx, ch in enumerate(stripped):
        while env_idx < len(env_matches) and idx >= env_matches[env_idx].start():
            depth += 1 if env_matches[env_idx].group(1) == "begin" else -1
            env_idx += 1
        if ch == "&" and depth == 0 and not _is_escaped_at(stripped, idx):
            raise LatexSanitizationError(
                detail="Ký tự '&' ngoài môi trường ma trận/hệ phương trình cần viết thành '\\&'.",
                question_id=question_id,
                field=field,
                offending_token="&",
            )

    return stripped


# Unicode math symbols AI/OCR text often contains. The exam fonts (TeX Gyre Termes and
# the default math font) have no glyph for them, so XeLaTeX would print a blank.
UNICODE_MATH_SYMBOLS: dict[str, str] = {
    "∈": r"\in", "∉": r"\notin", "∋": r"\ni", "⊂": r"\subset", "⊃": r"\supset",
    "⊆": r"\subseteq", "⊇": r"\supseteq", "∪": r"\cup", "∩": r"\cap", "∅": r"\emptyset",
    "∀": r"\forall", "∃": r"\exists", "∧": r"\land", "∨": r"\lor",
    "⇒": r"\Rightarrow", "⇔": r"\Leftrightarrow", "→": r"\to", "←": r"\leftarrow",
    "↔": r"\leftrightarrow", "⇌": r"\rightleftharpoons", "↑": r"\uparrow", "↓": r"\downarrow",
    "≤": r"\le", "≥": r"\ge", "≠": r"\ne", "≈": r"\approx", "≡": r"\equiv", "∼": r"\sim",
    "±": r"\pm", "∓": r"\mp", "×": r"\times", "÷": r"\div", "·": r"\cdot", "∘": r"\circ",
    "∞": r"\infty", "∑": r"\sum", "∏": r"\prod", "∫": r"\int", "∂": r"\partial",
    "∆": r"\Delta", "Δ": r"\Delta", "∇": r"\nabla", "∠": r"\angle", "⊥": r"\perp", "∥": r"\parallel",
    "′": r"{}^{\prime}", "″": r"{}^{\prime\prime}", "°": r"{}^{\circ}",
    "α": r"\alpha", "β": r"\beta", "γ": r"\gamma", "δ": r"\delta", "ε": r"\varepsilon",
    "θ": r"\theta", "λ": r"\lambda", "μ": r"\mu", "π": r"\pi", "ρ": r"\rho", "σ": r"\sigma",
    "τ": r"\tau", "φ": r"\varphi", "ω": r"\omega", "Ω": r"\Omega", "Π": r"\Pi", "Σ": r"\Sigma",
    # NFC turns U+2329/U+232A into these CJK brackets, which no exam font has.
    "〈": r"\langle", "〉": r"\rangle", "⟨": r"\langle", "⟩": r"\rangle",
    "ℝ": r"\mathbb{R}", "ℕ": r"\mathbb{N}", "ℤ": r"\mathbb{Z}", "ℚ": r"\mathbb{Q}", "ℂ": r"\mathbb{C}",
}
# Unicode superscripts/subscripts: no exam font has them (measured), so they become ^{}/_{}.
_SUPERSCRIPTS = dict(zip("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ", "0123456789+-=()ni", strict=True))
_SUBSCRIPTS = dict(zip("₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎", "0123456789+-=()", strict=True))
UNICODE_MATH_SYMBOLS.update({sup: "^{" + base + "}" for sup, base in _SUPERSCRIPTS.items()})
UNICODE_MATH_SYMBOLS.update({sub: "_{" + base + "}" for sub, base in _SUBSCRIPTS.items()})
# A run such as "⁻¹" must become one group (x^{-1}); "^{-} ^{1}" is a TeX error.
_SCRIPT_RUN_RE = re.compile(f"[{''.join(_SUPERSCRIPTS)}]+|[{''.join(_SUBSCRIPTS)}]+")


def _script_group(run: str) -> str:
    table, mark = (_SUPERSCRIPTS, "^") if run[0] in _SUPERSCRIPTS else (_SUBSCRIPTS, "_")
    return mark + "{" + "".join(table[c] for c in run) + "}"
SYMBOL_FONT_COMMAND = "\\lumisymbol"  # Latin Modern Math, declared in every template


def unicode_math_to_tex(math: str) -> str:
    """Rewrite Unicode math symbols of a math region as allowlisted LaTeX commands.

    Only in math context: ``\\text{…}`` keeps its characters (fixed later by
    ``math_glyphs``) and ``\\ce{…}`` gets mhchem's ASCII arrows.
    """

    def symbol(ch: str, context: str) -> str:
        if context == "math" and ch in UNICODE_MATH_SYMBOLS:
            return UNICODE_MATH_SYMBOLS[ch] + " "
        if context == "ce":
            return _CE_ARROWS.get(ch, ch)
        return ch

    def script(m: re.Match[str]) -> str:
        before = m.string[: m.start()].rstrip()
        # After a group (possibly another script) or at the start, give the script an
        # empty base so TeX never sees a double superscript/subscript.
        scripted = (*_SUPERSCRIPTS, *_SUBSCRIPTS, "′", "″", "°", "}", "^", "_")
        base = "{}" if not before or before.endswith(scripted) else ""
        return base + _script_group(m.group(0)) + " "

    math = _SCRIPT_RUN_RE.sub(script, math)
    return _rewrite_non_ascii(math, symbol)


def text_glyph(ch: str) -> str:
    """TeX for one text-mode character, so that it is never printed as a blank.

    Kept when the text font has it; a known math symbol becomes math (``∈`` → ``$\\in$``);
    otherwise the measured symbol fallback font prints it. A character no exam font
    has (CJK, emoji) is left for the compiler's missing-glyph guard to report.
    """
    if ch in UNICODE_MATH_SYMBOLS and not (is_measured(ch) and in_text_font(ch)):
        return f"${UNICODE_MATH_SYMBOLS[ch]}$"
    if in_text_font(ch):
        return ch
    if in_symbol_font(ch):
        return "{" + SYMBOL_FONT_COMMAND + " " + ch + "}"
    return ch


_LITERAL_ARG_COMMANDS = frozenset({"text", "mbox", "textbf", "textit", "textrm", "textnormal", "textup"})


def math_glyphs(expr: str) -> str:
    """Make every non-ASCII character of a validated math expression printable.

    The legacy math fonts have no glyph for any non-ASCII character, so a letter
    such as ``đ`` or a leftover symbol is set in the text font (``\\mbox``), or in
    the symbol fallback font. ``\\text{…}`` arguments only need the fallback for
    symbols; ``\\ce{…}`` is left to mhchem.
    """
    def glyph(ch: str, context: str) -> str:
        if context == "ce":
            return ch
        if context == "text":
            return text_glyph(ch)
        if in_text_font(ch):
            return "\\mbox{" + ch + "}"
        if in_symbol_font(ch):
            return "\\mbox{" + SYMBOL_FONT_COMMAND + " " + ch + "}"
        return ch

    return _rewrite_non_ascii(expr, glyph)


# mhchem reads ASCII arrows; Unicode ones inside \ce{…} are rewritten to them.
_CE_ARROWS = {"→": "->", "←": "<-", "↔": "<->", "⇌": "<=>", "⇄": "<=>", "↑": "^", "↓": "v"}


def _rewrite_non_ascii(expr: str, rewrite) -> str:
    """Apply ``rewrite(ch, context)`` to every non-ASCII character of a math expression.

    ``context`` is ``"math"``, ``"text"`` (argument of ``\\text``/``\\mbox``/…) or
    ``"ce"`` (argument of mhchem's ``\\ce``), tracked through nested braces.
    """
    out: list[str] = []
    stack: list[str] = []
    pending = "math"
    i, n = 0, len(expr)
    while i < n:
        ch = expr[i]
        if ch == "\\":
            match = re.match(r"\\([A-Za-z]+)", expr[i:])
            if match:
                name = match.group(1)
                pending = "ce" if name == "ce" else "text" if name in _LITERAL_ARG_COMMANDS else "math"
                out.append(match.group(0))
                i += len(match.group(0))
                continue
            out.append(expr[i : i + 2])
            i += 2
            continue
        context = stack[-1] if stack else "math"
        if ch == "{":
            stack.append(pending if pending != "math" else context)
            pending = "math"
            out.append(ch)
        elif ch == "}":
            if stack:
                stack.pop()
            out.append(ch)
        elif ord(ch) < 0x80:
            if not ch.isspace():
                pending = "math"
            out.append(ch)
        else:
            out.append(rewrite(ch, context))
        i += 1
    return "".join(out)


def sanitize_rich_text(
    text: str,
    *,
    question_id: str = "",
    field: str = "",
    preserve_newlines: bool = True,
) -> str:
    """Validate math regions and escape surrounding UTF-8 text into safe XeLaTeX source."""
    if not text:
        return ""
    tokens = tokenize_math_text(text, question_id=question_id, field=field)
    parts: list[str] = []
    for kind, chunk in tokens:
        if kind == "text":
            parts.append(escape_latex_text(chunk, preserve_newlines=preserve_newlines))
            continue
        # Known Unicode symbols become allowlisted commands (validated like typed ones);
        # any other non-ASCII character is then set in a font that has it.
        chunk = unicode_math_to_tex(unicodedata.normalize("NFC", chunk))
        clean_math = math_glyphs(validate_math_expression(chunk, question_id=question_id, field=field))
        parts.append(f"${clean_math}$" if kind == "math" else f"$${clean_math}$$")
    return "".join(parts).strip()


def sanitize_plain_text(text: str, *, question_id: str = "", field: str = "") -> str:
    """Escape plain metadata/header text with all math/commands neutralized."""
    if not text:
        return ""
    _check_control_chars(text, question_id=question_id, field=field)
    return escape_latex_text(text, preserve_newlines=False).strip()


def lint_question_latex(question: dict[str, Any]) -> list[dict[str, str]]:
    """Return structured LaTeX lint diagnostics for every rendered field of one question."""
    qid = str(question.get("id") or "")
    diagnostics: list[dict[str, str]] = []

    def _check(
        val: Any, field_name: str, *, preserve_newlines: bool = True, plain: bool = False
    ) -> None:
        if not isinstance(val, str) or not val.strip():
            return
        try:
            if plain:
                sanitize_plain_text(val, question_id=qid, field=field_name)
            else:
                sanitize_rich_text(
                    val, question_id=qid, field=field_name, preserve_newlines=preserve_newlines
                )
        except LatexSanitizationError as exc:
            diagnostics.append(
                {
                    "question_id": qid,
                    "field": field_name,
                    "detail": exc.detail,
                    "offending_token": exc.offending_token,
                }
            )

    _check(question.get("prompt"), "prompt")
    for idx, opt in enumerate(question.get("options") or []):
        if isinstance(opt, dict):
            _check(opt.get("text"), f"options[{idx}]", preserve_newlines=False)
    for idx, stmt in enumerate(question.get("statements") or []):
        if isinstance(stmt, dict):
            _check(stmt.get("text"), f"statements[{idx}]", preserve_newlines=False)
    _check(question.get("explanation"), "explanation")
    _check(question.get("rubric"), "rubric")

    expected = question.get("expectedAnswer") or question.get("expected_answer")
    if isinstance(expected, str):
        _check(expected, "expected_answer", preserve_newlines=False)
    elif question.get("type") == "short_answer" and isinstance(question.get("key"), str):
        _check(question.get("key"), "key", preserve_newlines=False)

    for b_idx, block in enumerate(question.get("blocks") or []):
        if not isinstance(block, dict):
            continue
        kind = block.get("kind")
        if kind in VISUAL_KINDS:
            try:
                validate_visual_block(block, require_spec=False)
            except (ValueError, TypeError, OverflowError, RecursionError) as exc:
                diagnostics.append(
                    {
                        "question_id": qid,
                        "field": f"blocks[{b_idx}]",
                        "detail": "Khối hình minh họa không hợp lệ.",
                        "offending_token": str(exc)[:120],
                    }
                )
            _check(block.get("alt"), f"blocks[{b_idx}].alt", plain=True)
        elif kind not in ("table", "note", "image", None):
            diagnostics.append(
                {
                    "question_id": qid,
                    "field": f"blocks[{b_idx}].kind",
                    "detail": "Loại khối nội dung không được hỗ trợ.",
                    "offending_token": str(kind)[:40],
                }
            )
        _check(block.get("caption"), f"blocks[{b_idx}].caption", preserve_newlines=False)
        _check(block.get("text"), f"blocks[{b_idx}].text")
        for h_idx, cell in enumerate(block.get("headers") or []):
            _check(cell, f"blocks[{b_idx}].headers[{h_idx}]", preserve_newlines=False)
        for r_idx, row in enumerate(block.get("rows") or []):
            if isinstance(row, list):
                for c_idx, cell in enumerate(row):
                    _check(
                        cell,
                        f"blocks[{b_idx}].rows[{r_idx}][{c_idx}]",
                        preserve_newlines=False,
                    )

    return diagnostics


def lint_group_latex(group: dict[str, Any]) -> list[dict[str, str]]:
    """Return structured LaTeX lint diagnostics for a shared reading/stimulus group."""
    gid = str(group.get("id") or "")
    diagnostics: list[dict[str, str]] = []
    for field_name, preserve in (("title", False), ("stimulus", True)):
        val = group.get(field_name)
        if isinstance(val, str) and val.strip():
            try:
                sanitize_rich_text(
                    val, question_id=gid, field=f"group.{field_name}", preserve_newlines=preserve
                )
            except LatexSanitizationError as exc:
                diagnostics.append(
                    {
                        "question_id": gid,
                        "field": f"group.{field_name}",
                        "detail": exc.detail,
                        "offending_token": exc.offending_token,
                    }
                )
    return diagnostics
