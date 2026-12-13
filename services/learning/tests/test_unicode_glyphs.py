"""No character of a question, source quote or header may print as a blank in the exam PDF.

Fonts lack glyphs for many Unicode symbols that AI answers, OCR and teachers type
(``′``, ``∈``, ``₂``…). The sanitizer rewrites each such character using the measured
coverage of the exam fonts (``font_coverage.json``); XeLaTeX only reports, it does not
substitute. The last test compiles every measured character for real.
"""

import json
import shutil
import unicodedata

import pytest

from app.modules.exam_export.compiler import XeLaTeXCompiler
from app.modules.exam_export.font_coverage import COVERAGE_PATH, in_symbol_font, in_text_font
from app.modules.exam_export.latex_sanitizer import (
    UNICODE_MATH_SYMBOLS,
    sanitize_plain_text,
    sanitize_rich_text,
)
from app.modules.exam_export.tex_builder import TEMPLATE_DIR


def _measured_chars() -> list[str]:
    data = json.loads(COVERAGE_PATH.read_text(encoding="utf-8"))
    return [chr(cp) for key in ("text_font", "symbol_font") for a, b in data[key] for cp in range(a, b + 1)]


def test_reported_symbols_are_rewritten_on_every_text_path():
    # The two characters of the reported failures (question text and source quote in solutions).
    assert sanitize_rich_text("x ∈ ℝ, f′(x) ≥ 0") == r"x $\in$ $\mathbb{R}$, f${}^{\prime}$(x) ≥ 0"
    assert sanitize_plain_text("“f′(x) = 2x”") == r"“f${}^{\prime}$(x) = 2x”"
    assert sanitize_rich_text("$f′(x) ∈ [0;1]$") == r"$f{}^{\prime} (x) \in  [0;1]$"
    assert sanitize_rich_text("CO₂ và x⁴") == r"CO$_{2}$ và x$^{4}$"


def test_math_context_is_respected():
    out = sanitize_rich_text(r"$v_{đầu}=\text{5 m/s ∈ A}$ và $\ce{H2O → H2 + O2}$")
    assert r"v_{\mbox{đ}\mbox{ầ}u}" in out  # letters set in the text font inside math
    assert r"\text{5 m/s $\in$ A}" in out  # symbol inside \text stays text-mode safe
    assert r"\ce{H2O -> H2 + O2}" in out  # mhchem gets its ASCII arrow


def test_every_symbol_rewrite_stays_inside_the_shared_allowlist():
    for symbol in UNICODE_MATH_SYMBOLS:
        sanitize_rich_text(f"$a {symbol} b$")
        sanitize_rich_text(f"a {symbol} b")


def test_coverage_table_decides_the_font():
    assert in_text_font("ầ") and in_text_font("α") and in_text_font("→")
    assert not in_text_font("′") and in_symbol_font("′")
    assert not in_text_font("∈") and in_symbol_font("∈")
    assert unicodedata.normalize("NFC", "à") == "à"  # decomposed Vietnamese is composed first
    assert sanitize_plain_text("à") == "à"


def test_every_template_declares_the_symbol_fallback_font():
    for template in TEMPLATE_DIR.glob("*.tex.j2"):
        assert r"\newfontfamily\lumisymbol{latinmodern-math.otf}" in template.read_text(encoding="utf-8"), template


@pytest.mark.skipif(shutil.which("xelatex") is None, reason="xelatex not installed (runs in the LaTeX worker image)")
def test_every_measured_character_compiles_without_blank_glyphs():
    chars = [c for c in _measured_chars() if c not in "\\{}$%#&_^~"]
    body: list[str] = []
    for i in range(0, len(chars), 40):
        chunk = "".join(chars[i : i + 40])
        body.append(sanitize_plain_text(chunk))
        body.append(sanitize_rich_text("$a" + " ".join(chunk) + "$"))
    preamble = (TEMPLATE_DIR / "thpt_solutions.tex.j2").read_text(encoding="utf-8").split("\\begin{document}")[0]
    preamble = "\n".join(line for line in preamble.splitlines() if "\\VAR{" not in line and "\\BLOCK{" not in line)
    tex = preamble + "\n\\begin{document}\n" + "\n\n".join(body) + "\n\\end{document}\n"
    result = XeLaTeXCompiler().compile_tex("glyphs.tex", tex, timeout_seconds=300)
    # The compiler fails on any "Missing character" (blank glyph), with the offending characters.
    assert result.ok, (result.errors or [])[:5]


def test_script_runs_become_one_group():
    assert sanitize_rich_text("$x⁻¹ + y₁₂$") == r"$x^{-1}  + y_{12}$"
    assert sanitize_plain_text("x⁻¹, m²") == r"x$^{-1}$, m²"


def test_adjacent_scripts_never_make_a_double_superscript():
    assert sanitize_rich_text("$x² ³$") == r"$x^{2}  {}^{3}$"
    assert sanitize_rich_text("$f′²$") == r"$f{}^{\prime} {}^{2}$"
