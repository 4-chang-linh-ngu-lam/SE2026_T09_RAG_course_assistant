"""The AI quiz side enforces the same LaTeX contract as Learning's XeLaTeX exam export."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from rag.generation.contracts.errors import ContractError
from rag.generation.tasks.quiz import review
from rag.generation.tasks.quiz.checks import (
    LATEX_ALLOWLIST_PATH,
    LATEX_MATH_COMMANDS,
    find_latex_syntax_issues,
)
from rag.generation.tasks.quiz.items import build_messages, build_messages_v2
from rag.generation.tasks.quiz.verify import ITEM_SPECS, checks_verifier

LEARNING_ALLOWLIST = (
    Path(__file__).resolve().parents[3]
    / "learning" / "app" / "modules" / "exam_export" / "latex_allowlist.json"
)


@pytest.mark.unit
def test_allowlist_is_byte_identical_to_learning_copy():
    if not LEARNING_ALLOWLIST.exists():
        pytest.skip("Learning service is not checked out next to rag")
    assert LATEX_ALLOWLIST_PATH.read_bytes() == LEARNING_ALLOWLIST.read_bytes()


@pytest.mark.unit
@pytest.mark.parametrize("text", [
    r"Giải hệ $\begin{cases}x+y=1\\x-y=3\end{cases}$.",
    r"Phản ứng $\ce{2H2 + O2 -> 2H2O}$ xảy ra khi $\overset{t^\circ}{\to}$.",
    r"Hàm số $\nearrow$ trên $(-\infty;1)$ và $\searrow$ trên $(1;+\infty)$.",
    r"Tính \(\dfrac{1}{2}+\sqrt[3]{8}\) và \[\int_0^1 x\,dx\].",
    r"Góc $\widehat{ABC}=60^\circ$, $\overrightarrow{AB}\cdot\overrightarrow{AC}=0$, $\boxed{x=2}$.",
    r"Lãi suất $5\%$ một năm; giá $10^{-3}\,\text{mol}$.",
    r"$\left\{\begin{array}{l}x\ge 1\\y\le 2\end{array}\right.$",
    "Nhiệt độ 25°C, khối lượng 2,5 kg.",
])
def test_printable_math_passes(text):
    assert find_latex_syntax_issues([text]) == []


@pytest.mark.unit
@pytest.mark.parametrize(("text", "issue"), [
    ("Giải phương trình x^2 - 4 = 0.", "math_outside_delimiters"),
    ("Số hạng a_n của dãy.", "math_outside_delimiters"),
    (r"Tính \frac{1}{2} bằng bao nhiêu?", "tex_outside_math:frac"),
    (r"Vẽ $\tikz \draw (0,0);$", "unsupported_tex:tikz"),
    (r"Tô màu $\color{red}{x}$", "unsupported_tex:color"),
    (r"Lệnh $\write18{id}$", "forbidden_tex:write18"),
    (r"Tăng $5%$", "unescaped_char:%"),
    (r"$a & b$", "ampersand_outside_env"),
    (r"$\begin{tabular}{c}x\end{tabular}$", "unsupported_env:tabular"),
    ("Thiếu đóng $x + 1", "unclosed_math"),
    (r"$\frac{1}{2$", "unbalanced_brace"),
    (r"$\left( x$", "unbalanced_left_right"),
])
def test_unprintable_math_is_reported(text, issue):
    assert issue in find_latex_syntax_issues([text])


def _ctx(text="Phương trình bậc hai có hai nghiệm."):
    return SimpleNamespace(evidence=[{"text": text}], task_input={})


@pytest.mark.unit
def test_checks_verifier_rejects_unprintable_math_and_retry_explains_it():
    item = {"type": "single_choice", "stem": "Nghiệm của x^2 - 4 = 0 là gì?",
            "correct_answer": "$x=\\pm 2$", "distractors": [{"text": "$x=4$"}, {"text": "$x=2$"}],
            "explanation": "Ta có $x^2=4$."}
    verdict = checks_verifier(item, _ctx())
    assert verdict.reject == "latex_unsupported"
    assert "latex_math_syntax_issue" in verdict.flags
    hint = ITEM_SPECS["single_choice"].retry_hint("latex_unsupported")
    assert hint and "$...$" in hint and "\\ce" in hint

    fixed = {**item, "stem": "Nghiệm của $x^2 - 4 = 0$ là gì?"}
    assert checks_verifier(fixed, _ctx()).reject is None


@pytest.mark.unit
def test_short_answer_value_is_plain_text_outside_the_contract():
    item = {"type": "short_answer", "stem": "Tính $x^2$ khi $x=3$.",
            "answer": {"kind": "text", "value": "x^2 = 9"}, "explanation": "Ta có $3^2=9$."}
    assert checks_verifier(item, _ctx()).reject is None


@pytest.mark.unit
def test_item_prompts_carry_the_math_notation_rule():
    evidence = [{"id": "e1", "source_id": "doc-1", "text": "Phương trình $x^2=4$ có nghiệm $x=\\pm 2$.",
                 "source_spans": [[0, 40]], "title": "Bài 1"}]
    task_input = {"type": "single_choice", "level": "biet", "grade": 10, "subject": "Toán",
                  "language": "vi", "facts": [{"statement": "x^2=4 có hai nghiệm", "kind": "property"}]}
    for builder in (build_messages, build_messages_v2):
        system = builder(task_input, evidence)[0]["content"]
        assert "MATH NOTATION" in system and "$\\ce{H2SO4}$" in system
    for exercise_type in ("short_answer", "short_essay"):
        system = build_messages({**task_input, "type": exercise_type, "source": "exercise"}, evidence)[0]["content"]
        assert "MATH NOTATION" in system


@pytest.mark.unit
def test_teacher_edit_cannot_reintroduce_unprintable_math():
    original = {"type": "single_choice", "stem": "Giá trị của $\\dfrac{1}{2}$ là?",
                "correct_answer": "$0{,}5$", "distractors": [{"text": "$2$"}, {"text": "$0{,}2$"}],
                "explanation": "Chia 1 cho 2.", "evidence": []}
    assert review.validate_edit(original, {**original, "stem": "Giá trị của $\\boxed{\\dfrac{1}{2}}$ là?"})
    with pytest.raises(ContractError, match="edit_invalid_text"):
        review.validate_edit(original, {**original, "stem": "Giá trị của $\\color{red}{\\dfrac{1}{2}}$ là?"})
    with pytest.raises(ContractError, match="edit_invalid_text"):
        review.validate_edit(original, {**original, "stem": "Giá trị của 1/2^1 là?"})


@pytest.mark.unit
def test_allowlist_covers_common_vietnamese_exam_notation():
    for cmd in ("overset", "underset", "stackrel", "boxed", "nearrow", "searrow", "dots", "colon",
                "square", "ce", "xrightarrow", "widehat", "overrightarrow", "dfrac"):
        assert cmd in LATEX_MATH_COMMANDS, cmd


# --- evidence tables printed with the question (tables.py) -------------------------------

_TABLE_TEXT = (
    "Bảng 2. Dân số Việt Nam (triệu người)\n"
    "| Năm | 2000 | 2010 | 2020 |\n"
    "| --- | --- | --- | --- |\n"
    "| Dân số | 77,6 | 87,1 | 97,6 |\n"
    "Dân số nước ta tăng liên tục."
)


@pytest.mark.unit
def test_evidence_tables_are_parsed_numbered_and_filtered():
    from rag.generation.tasks.quiz.tables import evidence_tables, parse_pipe_tables

    parsed = parse_pipe_tables(_TABLE_TEXT)
    assert parsed == [{"caption": "Bảng 2. Dân số Việt Nam (triệu người)",
                       "headers": ["Năm", "2000", "2010", "2020"],
                       "rows": [["Dân số", "77,6", "87,1", "97,6"]]}]
    evidence = [{"id": "e1", "text": _TABLE_TEXT}, {"id": "e2", "text": _TABLE_TEXT},
                {"id": "e3", "text": "| a |\n| --- |\n| 1 |"},                       # one column
                {"id": "e4", "text": "| x | y |\n| --- | --- |\n| $\\color{red}{1}$ | 2 |"}]  # unprintable
    tables = evidence_tables(evidence)
    assert [t["id"] for t in tables] == ["T1"] and tables[0]["record_id"] == "e1"


def _table_evidence():
    from rag.generation.contracts.evidence import evidence_items

    text = _TABLE_TEXT
    return evidence_items([{"id": "r1", "source_id": "doc-1", "section_path": ["Bài 2"], "text": text,
                            "source_spans": [{"start": 0, "end": len(text), "source_start": 0,
                                              "source_end": len(text), "block_id": "b1", "section_id": "s1"}]}])


@pytest.mark.unit
def test_item_prompt_and_schema_offer_only_real_tables_and_validation_copies_them():
    from rag.generation.tasks.quiz import items

    task_input = {"type": "single_choice", "level": "van_dung", "grade": 9, "subject": "Địa lí",
                  "language": "vi", "facts": [{"statement": "Dân số tăng từ 77,6 lên 97,6 triệu", "kind": "number"}]}
    evidence = _table_evidence()
    system, user = (m["content"] for m in items.build_messages_v2(task_input, evidence))
    assert "DATA TABLE OPTION" in system and '"tables"' in user and '"T1"' in user
    schema = items.build_schema_v2(task_input, evidence)
    assert schema["properties"]["table"]["enum"] == ["", "T1"]

    sid = items.sentence_id_index(evidence)[1]
    cite = [next(iter(sid))]
    value = {"stem": "Cho bảng số liệu sau. Dân số năm 2020 tăng bao nhiêu triệu người so với năm 2000?",
             "correct_answer": "$20$",
             "distractors": [{"text": "$9{,}5$", "misconception": "a"}, {"text": "$10{,}5$", "misconception": "b"},
                             {"text": "$30$", "misconception": "c"}],
             "explanation": "$97{,}6 - 77{,}6 = 20$.", "cite": cite, "table": "T1"}
    item = items.validate_v2(value, task_input, evidence)
    assert item["blocks"] == [{"kind": "table", "caption": "Bảng 2. Dân số Việt Nam (triệu người)",
                               "headers": ["Năm", "2000", "2010", "2020"],
                               "rows": [["Dân số", "77,6", "87,1", "97,6"]]}]
    # "bảng số liệu sau" is fine when the table is printed, not without it.
    assert checks_verifier(item, _ctx(_TABLE_TEXT)).reject is None
    no_table = {k: v for k, v in item.items() if k != "blocks"}
    assert checks_verifier(no_table, _ctx(_TABLE_TEXT)).reject == "non_self_contained"
    with pytest.raises(ContractError, match="unknown_table"):
        items.validate_v2({**value, "table": "T9"}, task_input, evidence)


@pytest.mark.unit
def test_teacher_edit_keeps_or_removes_the_table_but_cannot_forge_one():
    table = {"kind": "table", "caption": "", "headers": ["x", "y"], "rows": [["1", "2"]]}
    original = {"type": "short_answer", "stem": "Cho bảng sau. Tính $x+y$.", "blocks": [table],
                "answer": {"kind": "number", "value": "3"}, "explanation": "$1+2=3$.", "evidence": []}
    kept = review.validate_edit(original, {k: v for k, v in original.items() if k != "blocks"})
    assert kept["blocks"] == [table]
    removed = review.validate_edit(original, {**original, "stem": "Cho $x=1$, $y=2$. Tính $x+y$.", "blocks": []})
    assert "blocks" not in removed
    with pytest.raises(ContractError, match="edit_invalid_blocks"):
        review.validate_edit(original, {**original, "blocks": [{"kind": "image", "src": "http://x"}]})
