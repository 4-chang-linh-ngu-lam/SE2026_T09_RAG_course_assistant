"""Dual-Target Visual Blocks v1 in Learning: contract parity, storage, student safety, TeX export."""

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.common.errors import AppError
from app.modules.assessment.schemas import ContentBlock, Question
from app.modules.assessment.service import _public_question
from app.modules.bank.grading_engine import (
    check_option_bindings,
    normalize_ai_blocks,
    normalize_ai_item_to_bank,
    public_block,
    strip_answer_keys,
    visible_blocks,
    with_visible_blocks,
)
from app.modules.bank.service import _snapshot_question_from_bank_item
from app.modules.exam_export import visual_contract
from app.modules.exam_export.compiler import ASSET_NAME_RE, safe_asset_items
from app.modules.exam_export.latex_sanitizer import (
    LatexSanitizationError,
    lint_question_latex,
    sanitize_plain_text,
)
from app.modules.exam_export.service import _strip_sources_for_student
from app.modules.exam_export.shuffler import generate_exam_forms
from app.modules.exam_export.tex_builder import render_exam_tex, render_solutions_tex
from app.modules.exam_export.visual_contract import compute_spec_hash, validate_visual_block
from app.modules.exam_export.visual_tex import (
    FALLBACK_ALT,
    VisualTexError,
    render_visual_block,
    render_visual_block_tex,
    visual_block_tex,
)

HASH = "sha256:" + "a" * 64
ENGINE = {"name": "lumi-visual", "version": "1.0.0"}
SPECS = {
    "variation_table": {"function": {"class": "poly3", "expr": "x^3-3*x"}},
    "function_plot": {"function": {"class": "poly3", "expr": "x^3-3*x"}},
    "chem_structure": {"smiles": "CCO"},
}
SPEC_MARKER = "x^3-3*x"

VARIATION = {
    "xs": [
        {"tex": "-\\infty", "exact": "-inf"},
        {"tex": "-1", "exact": "-1"},
        {"tex": "1", "exact": "1"},
        {"tex": "+\\infty", "exact": "inf"},
    ],
    "d_marks": ["", "0", "0", ""],
    "signs": ["+", "-", "+"],
    "arrows": ["up", "down", "up"],
    "ys": [
        {"kind": "inf", "v": "-\\infty", "pos": "bottom"},
        {"kind": "value", "v": "2", "pos": "top"},
        {"kind": "value", "v": "-2", "pos": "bottom"},
        {"kind": "inf", "v": "+\\infty", "pos": "top"},
    ],
}
VARIATION_JUMP = {
    "xs": [
        {"tex": "-\\infty", "exact": "-inf"},
        {"tex": "1", "exact": "1"},
        {"tex": "+\\infty", "exact": "inf"},
    ],
    "d_marks": ["", "d", ""],
    "signs": ["-", "-"],
    "arrows": ["down", "down"],
    "ys": [
        {"kind": "value", "v": "0", "pos": "top"},
        {
            "kind": "jump",
            "left": {"v": "-\\infty", "pos": "bottom"},
            "right": {"v": "+\\infty", "pos": "top"},
        },
        {"kind": "value", "v": "0", "pos": "bottom"},
    ],
}
PLOT = {
    "window": {"x0": -3, "x1": 3, "y0": -3, "y1": 3},
    "segments": [[[-2, -1], [0, 0], [2, 1]]],
    "asymptotes": [
        {"type": "v", "x": 1},
        {"type": "h", "y": 0},
        {"type": "oblique", "slope": 1, "intercept": 0},
    ],
    "points": [{"x": 1, "y": 1, "label": "A(1, 1)", "guides": True}],
    "ticks": {"x": [-2, 0, 2], "y": [-2, 2]},
    "axis_labels": {"x": "x", "y": "y", "origin": "O"},
}
CHEM = {
    "atoms": [
        {"id": 0, "el": "C", "x": 0, "y": 0, "charge": 0, "h": 3},
        {"id": 1, "el": "C", "x": 1, "y": 0, "charge": 0, "h": 2},
        {"id": 2, "el": "O", "x": 2, "y": 0, "charge": 0, "h": 1},
    ],
    "bonds": [
        {"a": 0, "b": 1, "order": 1, "aromatic": False},
        {"a": 1, "b": 2, "order": 2, "aromatic": False},
    ],
    "viewBox": [-0.85, -0.85, 3.7, 1.7],
    "formula": "C2H6O",
    "style": "condensed_2d",
    "name": "",
}
ALL_KINDS = [
    ("variation_table", VARIATION),
    ("function_plot", PLOT),
    ("chem_structure", CHEM),
]
TABLE = {"kind": "table", "caption": "Bảng 1", "headers": ["x", "y"], "rows": [["1", "2"]]}


def visual(kind, computed, *, placement="stem", spec=False, alt="Mô tả hình minh họa.", **extra):
    block = {
        "id": f"{kind}-1",
        "kind": kind,
        "schema_version": 1,
        "origin": "teacher",
        "placement": placement,
        "computed": copy.deepcopy(computed),
        "spec_hash": HASH,
        "caption": "Hinh 1",
        "alt": alt,
    }
    if spec:
        block["spec"] = copy.deepcopy(SPECS[kind])
        block["engine"] = dict(ENGINE)
        block["spec_hash"] = compute_spec_hash(kind, SPECS[kind], engine_version=ENGINE["version"])
    block.update(extra)
    return block


def question_with(blocks, **extra):
    return {
        "id": "q1",
        "type": "single_choice",
        "prompt": "Cho hình sau. Chọn khẳng định đúng.",
        "points": 0.25,
        "section_key": "PART_1",
        "options": [
            {"id": "a", "text": "$1$"},
            {"id": "b", "text": "$2$"},
            {"id": "c", "text": "$3$"},
            {"id": "d", "text": "$4$"},
        ],
        "key": "a",
        "explanation": "Lời giải $x = 1$.",
        "blocks": blocks,
        **extra,
    }


def forms_for(questions, *, code="101"):
    settings = {
        "title": "Đề thử",
        "sections": [
            {
                "key": "PART_1",
                "title": "PHẦN I",
                "item_type": "single_choice",
                "shuffle_items": False,
                "shuffle_options": False,
            }
        ],
    }
    return generate_exam_forms(
        {"settings": settings, "questions": questions}, form_codes=[code], seed=7
    )


# ----------------------------------------------------------------------------- contract parity


def test_visual_contract_is_byte_identical_to_the_rag_contract():
    rag = Path(__file__).resolve().parents[2] / "rag" / "visual" / "contract.py"
    mine = Path(visual_contract.__file__)
    assert rag.read_bytes() == mine.read_bytes()


# ----------------------------------------------------------------------------- ContentBlock


@pytest.mark.parametrize(("kind", "computed"), ALL_KINDS)
def test_content_block_accepts_each_visual_kind_with_and_without_spec(kind, computed):
    plain = ContentBlock.model_validate(visual(kind, computed))
    assert plain.kind == kind and plain.spec is None and plain.engine is None
    assert plain.computed == validate_visual_block(visual(kind, computed))["computed"]

    teacher = ContentBlock.model_validate(visual(kind, computed, spec=True))
    dumped = teacher.model_dump(mode="json")
    assert dumped["spec"] == SPECS[kind] and dumped["engine"] == ENGINE
    assert dumped["placement"] == "stem" and dumped["alt"]


def test_content_block_keeps_the_stored_shape_of_table_note_and_image():
    table = ContentBlock(kind="table", headers=["x"], rows=[["1"]]).model_dump(mode="json")
    assert set(table) == {
        "kind",
        "caption",
        "headers",
        "rows",
        "text",
        "document_id",
        "document_version_id",
        "block_id",
        "page",
    }
    assert "spec" not in ContentBlock(kind="note", text="Ghi chú").model_dump(mode="json")
    ContentBlock.model_validate(
        {
            "kind": "image",
            "document_id": "00000000-0000-0000-0000-000000000001",
            "document_version_id": "00000000-0000-0000-0000-000000000002",
            "block_id": "p1-b1",
        }
    )
    with pytest.raises(ValidationError):  # an image still needs its three ids
        ContentBlock.model_validate({"kind": "image"})


def test_content_block_visuals_fail_closed():
    base = visual("variation_table", VARIATION)
    bad_computed = copy.deepcopy(VARIATION)
    bad_computed["signs"] = ["+"]
    mismatched = visual("function_plot", PLOT, spec=True, spec_hash=HASH)
    broken = [
        {**base, "kind": "bar_chart"},
        {**base, "schema_version": 2},
        {**base, "schema_version": None},
        {**base, "computed": None},
        {**base, "computed": bad_computed},
        {**base, "spec_hash": "sha256:zz"},
        {**base, "spec_hash": None},
        {**base, "origin": "student"},
        {**base, "placement": "footer"},
        {**base, "headers": ["x"]},
        {**base, "unexpected": 1},
        mismatched,  # spec does not match spec_hash
        {**TABLE, "spec": SPECS["variation_table"]},  # visual fields only on visual kinds
        {**TABLE, "computed": VARIATION},
    ]
    for payload in broken:
        with pytest.raises(ValidationError):
            ContentBlock.model_validate(payload)


def test_question_accepts_visual_blocks_next_to_tables():
    question = Question.model_validate(
        {
            "id": "q1",
            "type": "single_choice",
            "prompt": "Quan sát hình.",
            "points": 1,
            "options": [{"id": "a", "text": "1"}, {"id": "b", "text": "2"}],
            "key": "a",
            "blocks": [TABLE, visual("function_plot", PLOT, spec=True)],
        }
    )
    dumped = question.model_dump(mode="json")["blocks"]
    assert "spec" not in dumped[0] and dumped[1]["spec"] == SPECS["function_plot"]


# ----------------------------------------------------------------------------- normalize_ai_blocks


def test_normalize_ai_blocks_validates_the_new_kinds_and_keeps_old_ones():
    blocks = normalize_ai_blocks(
        [TABLE, visual("variation_table", VARIATION, spec=True), visual("chem_structure", CHEM)]
    )
    assert blocks[0] == TABLE
    assert blocks[1]["kind"] == "variation_table" and blocks[1]["spec"] == SPECS["variation_table"]
    assert blocks[2]["kind"] == "chem_structure" and "spec" not in blocks[2]

    for bad in (
        visual("variation_table", VARIATION, schema_version=2),
        visual("function_plot", PLOT, spec_hash="sha256:1234"),
        visual("chem_structure", {**CHEM, "atoms": []}),
        visual("function_plot", {**PLOT, "segments": [[[0, float("inf")], [1, 1]]]}),
        visual("function_plot", PLOT, spec=True, spec_hash=HASH),
        {"kind": "bar_chart"},
    ):
        with pytest.raises(AppError):
            normalize_ai_blocks([bad])
    with pytest.raises(AppError):  # still at most three blocks per AI item
        normalize_ai_blocks([visual("chem_structure", CHEM)] * 4)


def test_ai_item_with_a_visual_reaches_the_snapshot_and_students_only_see_computed():
    payload = {
        "idempotency_key": "draft-1",
        "item": {
            "type": "single_choice",
            "stem": "Cho bảng biến thiên. Hàm số đồng biến trên khoảng nào?",
            "correct_answer": "$(1; +\\infty)$",
            "distractors": [{"text": "$(-1; 1)$"}, {"text": "$(-2; 2)$"}, {"text": "$(0; 1)$"}],
            "explanation": "Đọc bảng biến thiên.",
            "blocks": [visual("variation_table", VARIATION, spec=True)],
        },
        "sources": [],
    }
    item = normalize_ai_item_to_bank(payload)
    assert item["body_json"]["blocks"][0]["spec"] == SPECS["variation_table"]
    row = SimpleNamespace(
        id="00000000-0000-0000-0000-000000000001",
        type=item["type"],
        prompt=item["prompt"],
        explanation=item["explanation"],
        rubric=item["rubric"],
        body_json=item["body_json"],
        key_json=item["key_json"],
        source_ref_json=item["source_ref_json"],
        default_points=1.0,
        topic="Hàm số",
    )
    snapshot = _snapshot_question_from_bank_item(row, {}, target_kind="ASSESSMENT")
    assert snapshot["blocks"][0]["spec"] == SPECS["variation_table"]  # teacher snapshot
    student = strip_answer_keys(snapshot)
    assert "spec" not in student["blocks"][0] and "engine" not in student["blocks"][0]
    assert student["blocks"][0]["computed"]["xs"][1]["tex"] == "-1"


# ----------------------------------------------------------------------------- student safety


def _mixed_blocks():
    return [
        visual("variation_table", VARIATION, spec=True),
        visual("function_plot", PLOT, placement="solution", spec=True, id="sol-plot"),
        TABLE,
    ]


def test_public_block_defaults_to_student_and_is_fail_closed():
    stem = visual("variation_table", VARIATION, spec=True)
    student = public_block(stem)
    assert student is not None and "spec" not in student and "engine" not in student
    assert public_block(visual("chem_structure", CHEM, placement="solution")) is None
    assert public_block(visual("variation_table", VARIATION, schema_version=9)) is None
    tampered = copy.deepcopy(stem)
    tampered["computed"]["signs"] = ["+"]
    assert public_block(tampered) is None
    assert public_block({"kind": "mystery"}) is None
    assert public_block("text") is None
    assert public_block(TABLE) == TABLE

    teacher = public_block(visual("function_plot", PLOT, placement="solution", spec=True), audience="teacher")
    assert teacher is not None and teacher["spec"] == SPECS["function_plot"]
    with pytest.raises(ValueError):
        public_block(stem, audience="admin")

    chem_teacher = visual("chem_structure", {**CHEM, "name": "Etanol"}, spec=True)
    chem_student = public_block(chem_teacher, audience="student")
    assert chem_student is not None
    assert "spec" not in chem_student and "engine" not in chem_student
    assert chem_student["computed"]["name"] == ""
    assert chem_student["computed"]["formula"] == ""
    rendered_chem = render_visual_block(chem_student)
    assert not rendered_chem.fallback and r"\begin{tikzpicture}[line width=0.6pt]" in rendered_chem.tex


def test_strip_answer_keys_and_visible_blocks_hide_spec_and_solution_from_students():
    question = question_with(_mixed_blocks())

    student = strip_answer_keys(question)
    assert [b["kind"] for b in student["blocks"]] == ["variation_table", "table"]
    assert "spec" not in student["blocks"][0] and "engine" not in student["blocks"][0]
    assert "key" not in student and "explanation" not in student

    teacher = strip_answer_keys(question, audience="teacher")
    assert [b["id"] for b in teacher["blocks"][:2]] == ["variation_table-1", "sol-plot"]
    assert teacher["blocks"][0]["spec"] == SPECS["variation_table"]

    assert [b["kind"] for b in visible_blocks(_mixed_blocks(), None)] == ["variation_table", "table"]
    assert len(visible_blocks(_mixed_blocks(), None, audience="teacher")) == 3
    scoped = with_visible_blocks(question, None)
    assert [b["kind"] for b in scoped["blocks"]] == ["variation_table", "table"]
    only_solution = with_visible_blocks(
        question_with([visual("chem_structure", CHEM, placement="solution")]), None
    )
    assert "blocks" not in only_solution


def test_assessment_view_and_student_safe_export_never_carry_spec_or_solution_blocks():
    question = question_with(_mixed_blocks())
    for shown in (
        _public_question(question, None),
        _strip_sources_for_student({}, [question], None)[1][0],
    ):
        text = json.dumps(shown, ensure_ascii=False)
        assert SPEC_MARKER not in text and "lumi-visual" not in text and '"spec"' not in text
        assert "sol-plot" not in text
        assert [b["kind"] for b in shown["blocks"]] == ["variation_table", "table"]
    # The teacher's own snapshot is untouched.
    assert question["blocks"][0]["spec"] == SPECS["variation_table"] and len(question["blocks"]) == 3


# ----------------------------------------------------------------------------- TeX generation


def test_variation_table_becomes_tkz_tab():
    tex = visual_block_tex(visual("variation_table", VARIATION))
    init_line = r"\tkzTabInit[lgt=1.20,espcl=2.40]{$x$/1,$y'$/1,$y$/2}{$-\infty$,$-1$,$1$,$+\infty$}"
    expected = (
        f"\\begin{{tikzpicture}}\n"
        f"{init_line}\n"
        f"\\tkzTabLine{{,+,z,-,z,+,}}\n"
        f"\\tkzTabVar{{-/$-\\infty$,+/$2$,-/$-2$,+/$+\\infty$}}\n"
        f"\\end{{tikzpicture}}"
    )
    assert tex == expected


def test_variation_table_forbidden_value_uses_the_d_syntax():
    tex = visual_block_tex(visual("variation_table", VARIATION_JUMP))
    assert r"\tkzTabLine{,-,d,-,}" in tex
    assert r"\tkzTabVar{+/$0$,-D+/$-\infty$/$+\infty$,-/$0$}" in tex


def test_function_plot_becomes_pgfplots_with_fixed_numbers():
    tex = visual_block_tex(visual("function_plot", PLOT))
    lines = tex.splitlines()
    assert lines[0] == r"\begin{tikzpicture}"
    assert lines[1].startswith(r"\begin{axis}[axis lines=middle,xmin=-3.0000,xmax=3.0000,")
    assert "xtick={-2.0000,2.0000}" in lines[1] and "ytick={-2.0000,2.0000}" in lines[1]
    assert r"\addplot[thick] coordinates {(-2.0000,-1.0000) (0.0000,0.0000) (2.0000,1.0000)};" in lines
    assert r"\draw[dashed] (axis cs:1.0000,-3.0000) -- (axis cs:1.0000,3.0000);" in lines
    assert r"\draw[dashed] (axis cs:-3.0000,0.0000) -- (axis cs:3.0000,0.0000);" in lines
    assert r"\draw[dashed] (axis cs:-3.0000,-3.0000) -- (axis cs:3.0000,3.0000);" in lines
    assert r"\draw[dotted] (axis cs:1.0000,0.0000) -- (axis cs:1.0000,1.0000);" in lines
    assert r"\node[above right,font=\scriptsize] at (axis cs:1.0000,1.0000) {$A(1, 1)$};" in lines
    assert lines[-2:] == [r"\end{axis}", r"\end{tikzpicture}"]
    lowered = tex.lower()
    for forbidden in ("expression", "gnuplot", "nan", "inf", "\\input", "\\write"):
        assert forbidden not in lowered


def test_function_plot_never_prints_nan_or_infinity():
    for bad in (float("nan"), float("inf"), 1e9):
        block = visual("function_plot", {**PLOT, "segments": [[[0, bad], [1, 1]]]})
        with pytest.raises(VisualTexError):
            visual_block_tex(block)
        rendered = render_visual_block(block)
        assert rendered.fallback and "nan" not in rendered.tex.lower()


def test_chem_structure_becomes_a_clean_tikzpicture():
    tex = visual_block_tex(visual("chem_structure", CHEM))
    lines = tex.splitlines()
    assert lines[0] == r"\begin{tikzpicture}[line width=0.6pt]" and lines[-1] == r"\end{tikzpicture}"
    assert sum(1 for line in lines if line.startswith(r"\draw (")) == 3  # single + double bond
    assert r"{$\mathrm{CH}_{3}$}" in tex and r"{$\mathrm{CH}_{2}$}" in tex
    assert r"{$\mathrm{OH}$}" in tex

    skeletal = visual_block_tex(visual("chem_structure", {**CHEM, "style": "skeletal"}))
    assert r"\mathrm{CH}" not in skeletal and r"{$\mathrm{OH}$}" in skeletal

    isolated_ch4 = {
        "atoms": [{"id": 0, "el": "C", "x": 0, "y": 0, "charge": 0, "h": 4}],
        "bonds": [],
        "viewBox": [-0.85, -0.85, 1.7, 1.7],
        "formula": "CH4",
        "style": "skeletal",
        "name": "",
    }
    ch4_skeletal_tex = visual_block_tex(visual("chem_structure", isolated_ch4))
    assert r"\mathrm{CH}_{4}" in ch4_skeletal_tex

    expanded_h2o = {
        "atoms": [
            {"id": 0, "el": "O", "x": 0.0, "y": 0.0, "charge": 0, "h": 0},
            {"id": 1, "el": "H", "x": 0.6, "y": 0.35, "charge": 0, "h": 0},
            {"id": 2, "el": "H", "x": -0.6, "y": 0.35, "charge": 0, "h": 0},
        ],
        "bonds": [
            {"a": 0, "b": 1, "order": 1, "aromatic": False},
            {"a": 0, "b": 2, "order": 1, "aromatic": False},
        ],
        "viewBox": [-1.45, -0.85, 2.9, 2.05],
        "formula": "H2O",
        "style": "expanded",
        "name": "",
    }
    expanded_tex = visual_block_tex(visual("chem_structure", expanded_h2o))
    assert r"{$\mathrm{O}$}" in expanded_tex and expanded_tex.count(r"{$\mathrm{H}$}") == 2


def test_variation_table_mid_values_emit_tkz_tab_ima():
    cubic_inflection = {
        "xs": [
            {"tex": r"-\infty", "exact": "-inf"},
            {"tex": "0", "exact": "0"},
            {"tex": r"+\infty", "exact": "+inf"},
        ],
        "d_marks": ["", "0", ""],
        "signs": ["+", "+"],
        "arrows": ["up", "up"],
        "ys": [
            {"kind": "inf", "v": r"-\infty", "pos": "bottom"},
            {"kind": "value", "v": "0", "pos": "mid"},
            {"kind": "inf", "v": r"+\infty", "pos": "top"},
        ],
    }
    tex = visual_block_tex(visual("variation_table", cubic_inflection))
    assert r"\tkzTabVar{-/$-\infty$,R/,+/$+\infty$}" in tex
    assert r"\tkzTabIma{1}{3}{2}{$0$}" in tex

    two_mids = {
        "xs": [
            {"tex": r"-\infty", "exact": "-inf"},
            {"tex": "-1", "exact": "-1"},
            {"tex": "0", "exact": "0"},
            {"tex": r"+\infty", "exact": "+inf"},
        ],
        "d_marks": ["", "", "0", ""],
        "signs": ["+", "+", "+"],
        "arrows": ["up", "up", "up"],
        "ys": [
            {"kind": "inf", "v": r"-\infty", "pos": "bottom"},
            {"kind": "value", "v": "-1", "pos": "mid"},
            {"kind": "value", "v": "0", "pos": "mid"},
            {"kind": "inf", "v": r"+\infty", "pos": "top"},
        ],
    }
    two_tex = visual_block_tex(visual("variation_table", two_mids))
    assert r"\tkzTabVar{-/$-\infty$,R/,R/,+/$+\infty$}" in two_tex
    assert r"\tkzTabIma{1}{4}{2}{$-1$}" in two_tex
    assert r"\tkzTabIma{1}{4}{3}{$0$}" in two_tex


def test_chem_structure_charges_triple_and_aromatic_bonds():
    ions = {
        "atoms": [
            {"id": 0, "el": "Na", "x": 0, "y": 0, "charge": 1, "h": 0},
            {"id": 1, "el": "Cl", "x": 2, "y": 0, "charge": -1, "h": 0},
            {"id": 2, "el": "Mg", "x": 4, "y": 0, "charge": 2, "h": 0},
        ],
        "bonds": [],
        "viewBox": [-1, -1, 7, 2],
        "formula": "NaClMg",
        "style": "condensed_2d",
        "name": "",
    }
    tex = visual_block_tex(visual("chem_structure", ions))
    assert r"\mathrm{Na}^{+}" in tex and r"\mathrm{Cl}^{-}" in tex and r"\mathrm{Mg}^{2+}" in tex

    rings = {
        **CHEM,
        "bonds": [
            {"a": 0, "b": 1, "order": 3, "aromatic": False},
            {"a": 1, "b": 2, "order": 1, "aromatic": True},
        ],
    }
    lines = visual_block_tex(visual("chem_structure", rings)).splitlines()
    assert sum(1 for line in lines if line.startswith(r"\draw (")) == 4  # triple + single
    assert sum(1 for line in lines if line.startswith(r"\draw[dashed] (")) == 1  # aromatic mark


def test_unsafe_visual_blocks_fall_back_to_sanitized_alt():
    ALT = "Bảng biến thiên của hàm bậc ba."

    def broken(index, tex):
        computed = copy.deepcopy(VARIATION)
        computed["xs"][index]["tex"] = tex
        return visual("variation_table", computed, alt=ALT)

    for tex in (
        "^^5cinput",  # TeX char-code escape for a backslash
        r"\frac{1}",  # missing argument
        r"\input{secret}",  # command outside the allowlist
        r"\unknown",
    ):
        rendered = render_visual_block(broken(1, tex))
        assert rendered.fallback and rendered.tex == sanitize_plain_text(ALT)

    inconsistent = copy.deepcopy(VARIATION)
    inconsistent["arrows"] = ["down", "down", "up"]  # signs say "+" first
    assert render_visual_block(visual("variation_table", inconsistent)).fallback

    hostile = render_visual_block({**broken(1, r"\input{x}"), "alt": r"Hình \input{secret} 100% #1"})
    assert hostile.fallback
    assert "\\input" not in hostile.tex and "\\%" in hostile.tex and "\\#" in hostile.tex


def test_render_never_raises_and_always_returns_something_printable():
    for garbage in (None, 5, "x", [], {}, {"kind": "function_plot"}, {"kind": "mystery", "alt": 3}):
        rendered = render_visual_block(garbage)
        assert rendered.fallback and rendered.tex
    assert render_visual_block({"alt": ""}).tex == render_visual_block(None).tex
    assert FALLBACK_ALT.startswith("[Hình")
    assert render_visual_block_tex(visual("chem_structure", CHEM)).startswith(r"\begin{tikzpicture}")


def test_tex_uses_computed_only_and_revalidates_the_spec_hash():
    block = visual("function_plot", PLOT, spec=True)
    assert SPEC_MARKER not in visual_block_tex(block)
    forged = {**block, "spec": {"function": {"class": "poly3", "expr": "x^3"}}}
    with pytest.raises(VisualTexError):
        visual_block_tex(forged)
    assert render_visual_block(forged).fallback


# ----------------------------------------------------------------------------- exam documents


def test_exam_tex_loads_tikz_packages_only_when_there_is_a_visual():
    plain = render_exam_tex(forms_for([question_with([TABLE])])[0])
    for package in ("{tikz}", "{pgfplots}", "{tkz-tab}", "compat=1.18"):
        assert package not in plain

    tex = render_exam_tex(
        forms_for([question_with([visual("variation_table", VARIATION, spec=True)])])[0]
    )
    for line in (
        r"\usepackage{tikz}",
        r"\usepackage{pgfplots}",
        r"\pgfplotsset{compat=1.18}",
        r"\usepackage{tkz-tab}",
    ):
        assert line in tex
    assert tex.index(r"\usepackage{tkz-tab}") < tex.index(r"\begin{document}")
    assert r"\tkzTabInit" in tex and "Hinh 1" in tex
    assert SPEC_MARKER not in tex and "\\VAR{" not in tex and "\\BLOCK{" not in tex


def test_exam_prints_stem_visuals_and_solutions_print_only_solution_visuals_for_teachers():
    questions = [
        question_with(
            [
                visual("variation_table", VARIATION, spec=True),
                visual("function_plot", PLOT, placement="solution", spec=True, id="sol-plot"),
            ]
        )
    ]
    forms = forms_for(questions)
    exam = render_exam_tex(forms[0])
    assert r"\tkzTabInit" in exam and r"\begin{axis}" not in exam

    teacher = render_solutions_tex(forms[0], audience_mode="TEACHER_FULL")
    assert r"\begin{axis}" in teacher and r"\tkzTabInit" not in teacher
    assert r"\usepackage{pgfplots}" in teacher and r"\usepackage{tkz-tab}" in teacher

    student = render_solutions_tex(forms[0], audience_mode="STUDENT_SAFE")
    assert r"\begin{axis}" not in student and r"\usepackage{tikz}" not in student

    no_solution_visual = forms_for([question_with([TABLE])])[0]
    assert r"\usepackage{tikz}" not in render_solutions_tex(no_solution_visual, audience_mode="TEACHER_FULL")


def test_option_placement_prints_with_the_paper_and_bad_placement_never_does():
    on_paper = render_exam_tex(forms_for([question_with([visual("chem_structure", CHEM, placement="option")])])[0])
    assert r"\begin{tikzpicture}[line width=0.6pt]" in on_paper

    odd = visual("chem_structure", CHEM, placement="elsewhere")
    hidden = render_exam_tex(forms_for([question_with([odd])])[0])
    assert r"\begin{tikzpicture}" not in hidden and r"\usepackage{tikz}" not in hidden


def test_a_broken_visual_falls_back_without_failing_the_exam():
    alt = "Bảng biến thiên (lỗi dữ liệu)."
    broken = visual("variation_table", {**VARIATION, "signs": ["+"]}, alt=alt)
    tex = render_exam_tex(forms_for([question_with([broken, TABLE])])[0])
    assert "\\textit{" + sanitize_plain_text(alt) + "}" in tex
    assert r"\tkzTabInit" not in tex and r"\begin{tabular}" in tex


def test_unknown_block_kind_is_refused_not_turned_into_a_note():
    with pytest.raises(LatexSanitizationError) as exc:
        render_exam_tex(forms_for([question_with([{"kind": "mystery", "text": "ẩn"}])])[0])
    assert exc.value.field == "blocks[0].kind" and exc.value.question_id == "q1"
    # Legacy blocks without a kind keep rendering as notes.
    note = render_exam_tex(forms_for([question_with([{"text": "Note them."}])])[0])
    assert "Note them." in note


# ----------------------------------------------------------------------------- lint and assets


def test_lint_validates_visual_blocks_caption_alt_and_unknown_kinds():
    good = question_with([visual("function_plot", PLOT, spec=True)])
    assert lint_question_latex(good) == []

    tampered = visual("function_plot", PLOT)
    tampered["computed"]["window"]["x1"] = tampered["computed"]["window"]["x0"]
    diagnostics = lint_question_latex(question_with([tampered]))
    assert [d["field"] for d in diagnostics] == ["blocks[0]"]

    bad_caption = lint_question_latex(question_with([visual("chem_structure", CHEM, caption="$\\input{x}$")]))
    assert any(d["field"] == "blocks[0].caption" for d in bad_caption)
    bad_alt = lint_question_latex(question_with([visual("chem_structure", CHEM, alt="a\x01b")]))
    assert any(d["field"] == "blocks[0].alt" for d in bad_alt)

    unknown = lint_question_latex(question_with([{"kind": "mystery"}]))
    assert [d["field"] for d in unknown] == ["blocks[0].kind"]
    assert lint_question_latex(question_with([TABLE])) == []


def test_asset_names_allow_generated_png_and_pdf_only():
    for name in ("fig-0123456789abcdef.png", "fig-0123456789abcdef.pdf"):
        assert ASSET_NAME_RE.match(name)
        assert safe_asset_items({name: b"data"}) == [(name, b"data")]
    for name in (
        "fig-0123456789abcdef.svg",
        "fig-0123456789abcdef.pdf.tex",
        "fig-0123456789ABCDEF.pdf",
        "fig-0123456789abcde.pdf",
        "../fig-0123456789abcdef.pdf",
    ):
        assert not ASSET_NAME_RE.match(name)
        with pytest.raises(ValueError):
            safe_asset_items({name: b"data"})


SIGN_ONLY = {**{k: v for k, v in VARIATION.items() if k != "ys"}, "ys": [], "rows": ["sign"], "fn": "f"}


def test_variation_tex_names_the_function_and_draws_a_sign_table_without_values():
    full = visual_block_tex(visual("variation_table", {**VARIATION, "fn": "f"}))
    assert "$f'(x)$/1,$f(x)$/2" in full and r"\tkzTabVar" in full
    sign = visual_block_tex(visual("variation_table", SIGN_ONLY))
    assert "{$x$/1,$f'(x)$/1}" in sign
    assert r"\tkzTabLine" in sign and r"\tkzTabVar" not in sign
    plain = visual_block_tex(visual("variation_table", VARIATION))
    assert "$y'$/1,$y$/2" in plain


# ----------------------------------------------------------------------------- option binding (P1b)


def _bound(option_id, *, block_id):
    return visual("variation_table", VARIATION, placement="option", option_id=option_id, id=block_id)


def test_option_id_needs_option_placement_and_a_safe_id():
    assert validate_visual_block(_bound("b", block_id="v-b"))["option_id"] == "b"
    assert "option_id" not in validate_visual_block(visual("variation_table", VARIATION))
    with pytest.raises(ValueError):
        validate_visual_block(visual("variation_table", VARIATION, option_id="b"))  # stem
    with pytest.raises(ValueError):
        validate_visual_block(_bound("b c", block_id="v-b"))
    # A legacy ``option`` block without option_id stays valid.
    validate_visual_block(visual("variation_table", VARIATION, placement="option"))


def test_question_refuses_a_figure_bound_to_a_missing_option():
    ok = Question.model_validate({**question_with([_bound("c", block_id="v-c")]), "points": 1})
    assert ok.blocks[0].option_id == "c"
    assert ok.model_dump(mode="json")["blocks"][0]["option_id"] == "c"
    with pytest.raises(ValidationError):
        Question.model_validate({**question_with([_bound("z", block_id="v-z")]), "points": 1})


def test_check_option_bindings():
    check_option_bindings([_bound("a", block_id="v-a"), TABLE], ["a", "b"])
    with pytest.raises(AppError):
        check_option_bindings([_bound("q", block_id="v-q")], ["a", "b"])
    with pytest.raises(AppError):
        check_option_bindings([_bound("a", block_id="v-a")], [])


def test_option_figures_follow_their_option_through_shuffling():
    blocks = [_bound(oid, block_id=f"v-{oid}") for oid in ("d", "a")]
    q = question_with(blocks)
    settings = {
        "title": "Đề",
        "sections": [{"key": "PART_1", "title": "PHẦN I", "item_type": "single_choice",
                      "shuffle_items": False, "shuffle_options": True}],
    }
    forms = generate_exam_forms({"settings": settings, "questions": [q]}, form_codes=["101", "102", "103"], seed=3)
    for form in forms:
        rendered = form.sections[0].questions[0]
        label_of = {opt[3]: opt[0] for opt in rendered.options}
        tex = render_exam_tex(form)
        printed = [label_of["a"], label_of["d"]]
        positions = [tex.index(rf"\textbf{{{label}.}}\par\nopagebreak") for label in sorted(printed)]
        assert positions == sorted(positions)  # printed in label order
        assert tex.count(r"\nopagebreak") == 2
        assert tex.count(r"\begin{minipage}[t]{0.49\linewidth}") == 2  # two per row


def test_ai_option_refs_map_to_the_shuffled_bank_option_ids():
    payload = {
        "idempotency_key": "draft-opt",
        "item": {
            "type": "single_choice",
            "stem": "Bảng biến thiên nào sau đây là của hàm số $y = x^3 - 3x$?",
            "correct_answer": "Bảng 1",
            "distractors": [{"text": "Bảng 2"}, {"text": ""}, {"text": "Bảng 4"}],
            "blocks": [_bound("answer:0", block_id="v-key"), _bound("distractor:2", block_id="v-d2")],
        },
        "sources": [],
    }
    item = normalize_ai_item_to_bank(payload)
    by_id = {o["id"]: o["text"] for o in item["body_json"]["options"]}
    key_block, d2_block = item["body_json"]["blocks"]
    assert key_block["option_id"] == item["key_json"]["correct_option_id"]
    assert by_id[d2_block["option_id"]] == "Bảng 4"
    for bad in ("distractor:1", "distractor:7", "answer:1"):  # empty, absent, not a key
        broken = copy.deepcopy(payload)
        broken["item"]["blocks"] = [_bound(bad, block_id="v-x")]
        with pytest.raises(AppError):
            normalize_ai_item_to_bank(broken)


def test_one_figure_per_option_and_bound_figures_do_not_eat_the_block_budget():
    with pytest.raises(AppError):
        check_option_bindings([_bound("a", block_id="v-1"), _bound("a", block_id="v-2")], ["a", "b"])
    with pytest.raises(ValidationError):
        Question.model_validate(
            {**question_with([_bound("a", block_id="v-1"), _bound("a", block_id="v-2")]), "points": 1})
    four = [_bound(oid, block_id=f"v-{oid}") for oid in ("a", "b", "c", "d")]
    Question.model_validate({**question_with(four), "points": 1})
    assert len(normalize_ai_blocks([*four, TABLE, TABLE, TABLE])) == 7
    with pytest.raises(AppError):
        normalize_ai_blocks([*four, TABLE, TABLE, TABLE, TABLE])
