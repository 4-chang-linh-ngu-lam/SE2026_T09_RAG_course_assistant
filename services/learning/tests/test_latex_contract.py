"""Shared LaTeX allowlist, missing-glyph detection and the golden-exam XeLaTeX smoke."""

import shutil
from pathlib import Path

import pytest

from app.modules.exam_export.compiler import CompileResult, missing_glyph_errors
from app.modules.exam_export.latex_sanitizer import (
    ALLOWED_MATH_COMMANDS,
    ALLOWLIST_PATH,
    LatexSanitizationError,
    lint_question_latex,
    validate_math_expression,
)
from app.modules.exam_export.smoke import golden_snapshot, run_smoke

RAG_ALLOWLIST = (
    Path(__file__).resolve().parents[2] / "rag" / "generation" / "contracts" / "latex_allowlist.json"
)


def test_allowlist_is_byte_identical_to_rag_copy():
    if not RAG_ALLOWLIST.exists():
        pytest.skip("rag library is not checked out next to learning")
    assert ALLOWLIST_PATH.read_bytes() == RAG_ALLOWLIST.read_bytes()


@pytest.mark.parametrize(
    "expr",
    [
        r"\overset{t^\circ}{\longrightarrow}",
        r"\underset{x\to 0}{\lim}",
        r"\stackrel{?}{=}",
        r"\boxed{x=2}",
        r"x \nearrow \quad y \searrow",
        r"1,2,\dots,n",
        r"f\colon A\to B",
        r"\square ABCD",
        r"\langle a,b\rangle",
        r"\left\lfloor x\right\rfloor",
        r"A\Longrightarrow B",
    ],
)
def test_common_exam_notation_is_allowed(expr):
    validate_math_expression(expr)


@pytest.mark.parametrize("expr", [r"\color{red}{x}", r"\includegraphics{a.png}", r"\tikz \draw (0,0);"])
def test_unprintable_commands_stay_rejected(expr):
    with pytest.raises(LatexSanitizationError):
        validate_math_expression(expr)


def test_new_commands_are_in_the_loaded_allowlist():
    assert {"overset", "nearrow", "searrow", "dots", "colon", "square", "boxed", "stackrel"} <= ALLOWED_MATH_COMMANDS


def test_missing_glyph_is_mapped_to_its_question():
    tex = "\\begin{document}\n% LUMI_Q_START:q-7\nCâu 7. Giá trị ≈ 1,41\n\\end{document}\n"
    # Real XeLaTeX log lines wrap at 79 columns, cutting the font name and the "!".
    log = "Missing character: There is no ≈ (U+2248) in font TeX Gyre Termes/OT:script=lat\nn;language=dflt;!\n" * 2
    errors = missing_glyph_errors(tex, log)
    assert len(errors) == 1
    assert errors[0]["question_id"] == "q-7" and errors[0]["line"] == 3
    assert "U+2248" in errors[0]["message"]
    assert missing_glyph_errors(tex, "Output written on De_101.pdf (2 pages).") == []


class _RecordingCompiler:
    def __init__(self):
        self.names: list[str] = []

    def compile_tex(self, filename, tex_source, *, timeout_seconds, assets=None):
        self.names.append(filename)
        assert "\\VAR{" not in tex_source and "\\BLOCK{" not in tex_source
        return CompileResult(ok=True, pdf_bytes=b"%PDF-1.4", page_count=1)


def test_golden_exam_lints_and_builds_every_artifact_offline(tmp_path):
    for question in golden_snapshot()["questions"]:
        assert lint_question_latex(question) == [], question["id"]
    compiler = _RecordingCompiler()
    report = run_smoke(tmp_path, compiler=compiler)
    assert report["ok"]
    assert set(compiler.names) == {
        "De_101.tex", "De_102.tex", "Dap_an_tong_hop.tex", "Loi_giai_chi_tiet.tex",
        "Phieu_to_THPT_2025.tex", "Ma_tran_dac_ta.tex",
    }
    assert (tmp_path / "De_101.tex").read_text(encoding="utf-8").count("% LUMI_Q_START:") == 8


@pytest.mark.skipif(shutil.which("xelatex") is None, reason="xelatex not installed (runs in the LaTeX worker image)")
def test_golden_exam_compiles_with_real_xelatex(tmp_path):
    report = run_smoke(tmp_path)
    failed = {name: entry for name, entry in report["artifacts"].items() if not entry["ok"]}
    assert not failed, failed
    assert all(entry["pages"] >= 1 for entry in report["artifacts"].values())


