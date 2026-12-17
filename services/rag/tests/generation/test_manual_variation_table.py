"""P1a: teacher/AI-declared variation and sign tables of an abstract f (``spec.manual``)."""
import pytest
from rag.generation.contracts.schema_subset import check
from rag.generation.tasks.quiz import items, visual_check
from rag.visual import (
    VisualContractError,
    build_variation_table_block,
    public_visual_block,
    table_facts,
    validate_visual_block,
)

pytestmark = pytest.mark.unit

CUBIC = {"xs": ["-inf", "-1", "1", "+inf"], "signs": ["+", "-", "+"],
         "marks": ["", "0", "0", ""], "ys": ["-inf", "3", "-1", "+inf"]}
HYPERBOLA = {"xs": ["-inf", "1", "+inf"], "signs": ["-", "-"], "marks": ["", "d", ""],
             "ys": ["2", {"left": "-inf", "right": "+inf"}, "2"]}
SIGNS = {"xs": ["-inf", "-2", "0", "3", "+inf"], "signs": ["+", "-", "-", "+"],
         "marks": ["", "0", "0", "d", ""]}


def _table(manual, **extra):
    return build_variation_table_block({"manual": manual, **extra})


# --------------------------------------------------------------------------- engine

def test_declared_table_is_drawn_with_derived_positions_and_f_labels():
    block = _table(CUBIC)
    computed = block["computed"]
    assert computed["fn"] == "f"
    assert [y["pos"] for y in computed["ys"]] == ["bottom", "top", "bottom", "top"]
    assert [y["v"] for y in computed["ys"]] == [r"-\infty", "3", "-1", r"+\infty"]
    assert computed["arrows"] == ["up", "down", "up"]
    assert block["spec"] == {"manual": CUBIC, "fn": "f", "rows": ["sign", "variation"]}
    assert validate_visual_block(block, require_spec=True)["spec_hash"] == block["spec_hash"]


def test_values_are_canonicalised_and_fractions_typeset():
    block = _table({"xs": ["-inf", "2/4", "+inf"], "signs": ["-", "+"], "marks": ["", "0", ""],
                    "ys": ["+inf", "-1,5", "+inf"]})
    assert block["spec"]["manual"]["xs"] == ["-inf", "1/2", "+inf"]
    assert block["spec"]["manual"]["ys"] == ["+inf", "-1.5", "+inf"]
    assert block["computed"]["xs"][1]["tex"] == r"\frac{1}{2}"


def test_jump_column_and_function_name():
    block = _table(HYPERBOLA, fn="g")
    jump = block["computed"]["ys"][1]
    assert jump["kind"] == "jump"
    assert jump["left"] == {"v": r"-\infty", "pos": "bottom"}
    assert jump["right"] == {"v": r"+\infty", "pos": "top"}
    assert block["computed"]["fn"] == "g"


def test_sign_table_has_no_values():
    block = _table(SIGNS, rows=["sign"])
    assert block["computed"]["ys"] == [] and block["computed"]["rows"] == ["sign"]
    assert block["alt"] == "Bảng xét dấu của đạo hàm."
    assert public_visual_block(block)["computed"]["rows"] == ["sign"]


def test_function_spec_can_ask_for_the_sign_table_only():
    block = build_variation_table_block(
        {"function": {"class": "poly3", "expr": "x^3 - 3*x"}, "rows": ["sign"], "fn": "f"})
    assert block["computed"]["ys"] == [] and block["computed"]["d_marks"] == ["", "0", "0", ""]
    assert block["spec"]["fn"] == "f"


@pytest.mark.parametrize(("manual", "code"), [
    ({**CUBIC, "ys": ["-inf", "-3", "-1", "+inf"]}, "manual_arrow_value_conflict"),
    ({**CUBIC, "xs": ["-inf", "1", "-1", "+inf"]}, "manual_xs_not_increasing"),
    ({**CUBIC, "xs": ["-inf", "+inf", "1", "+inf"]}, "manual_infinity_inside"),
    ({**CUBIC, "marks": ["", "", "0", ""]}, "manual_sign_change_without_mark"),
    ({**CUBIC, "marks": ["0", "0", "0", ""]}, "manual_mark_at_border"),
    ({**CUBIC, "ys": ["-inf", "+inf", "-1", "+inf"]}, "manual_infinite_value_needs_d"),
    ({**CUBIC, "ys": ["-inf", "3", "-1"]}, "invalid_manual_ys"),
    ({**CUBIC, "ys": ["-inf", "ba", "-1", "+inf"]}, "invalid_manual_value"),
    ({**HYPERBOLA, "ys": ["2", "+inf", "2"]}, "invalid_manual_jump"),
    ({**CUBIC, "signs": ["+", "-"]}, "invalid_manual_signs"),
])
def test_inconsistent_tables_are_refused(manual, code):
    with pytest.raises(VisualContractError) as err:
        _table(manual)
    assert str(err.value).startswith(code)


def test_sign_table_must_not_carry_values():
    with pytest.raises(VisualContractError):
        _table(CUBIC, rows=["sign"])


def test_contract_rejects_a_bad_stored_manual_spec_and_rows():
    block = _table(CUBIC)
    for spec in ({**block["spec"], "rows": ["variation"]},
                 {**block["spec"], "fn": "h"},
                 {**block["spec"], "function": {"class": "poly3", "expr": "x^3"}},
                 {**block["spec"], "manual": {**CUBIC, "signs": ["+", "x", "+"]}}):
        with pytest.raises(VisualContractError):
            validate_visual_block({**block, "spec": spec}, require_spec=True)
    forged = {**block, "computed": {**block["computed"], "rows": ["sign"]}}
    with pytest.raises(VisualContractError):
        validate_visual_block(forged)  # sign-only rows with values


# --------------------------------------------------------------------------- facts / answer check

def test_table_facts():
    facts = table_facts({"manual": CUBIC})
    assert [(i["a"], i["b"]) for i in facts["increasing"]] == [(float("-inf"), -1.0), (1.0, float("inf"))]
    assert [(p["x"], p["y"]) for p in facts["maxima"]] == [(-1.0, 3.0)]
    hyp = table_facts({"manual": HYPERBOLA})
    assert hyp["vertical_asymptotes"] == [1.0] and hyp["horizontal_asymptotes"] == [2.0]
    signs = table_facts({"manual": SIGNS, "rows": ["sign"]})
    assert signs["maxima"] is None and signs["breaks"] == [3.0]


def _choice(stem, key, distractors, block):
    return {"type": "single_choice", "stem": stem, "correct_answer": key,
            "distractors": [{"text": d} for d in distractors], "blocks": [block]}


def test_answer_check_reads_a_declared_table():
    block = _table(CUBIC)
    ok = _choice("Giá trị cực đại của hàm số đã cho bằng", "$3$", ["$-1$", "$1$", "$-3$"], block)
    assert visual_check.check_visual_answer(ok) is None
    wrong = _choice("Giá trị cực đại của hàm số đã cho bằng", "$-1$", ["$3$", "$1$"], block)
    assert visual_check.check_visual_answer(wrong) == "visual_key_mismatch"
    hyp = _table(HYPERBOLA)
    assert visual_check.check_visual_answer(
        _choice("Tiệm cận ngang của đồ thị hàm số đã cho là", "$y = 1$", ["$y = 2$"], hyp)) \
        == "visual_key_mismatch"


def test_sign_table_checks_monotonicity_and_count_but_not_values():
    block = _table(SIGNS, rows=["sign"])
    inc = "Cho hàm số $f(x)$ có bảng xét dấu đạo hàm như sau. Hàm số đã cho đồng biến trên khoảng nào?"
    assert visual_check.check_visual_answer(
        _choice(inc, "$(-\\infty; -2)$", ["$(-2; 0)$", "$(0; 3)$"], block)) is None
    assert visual_check.check_visual_answer(
        _choice(inc, "$(-2; 0)$", ["$(-\\infty; -3)$"], block)) == "visual_key_mismatch"
    # f may be undefined at the "d" column: a claim across it gets no verdict.
    dec = inc.replace("đồng biến", "nghịch biến")
    assert visual_check.check_visual_answer(_choice(dec, "$(2; 4)$", ["$(-3; -2)$"], block)) is None
    # Extrema are unknown when the sign table has an undefined column.
    count = "Hàm số đã cho có bao nhiêu điểm cực trị?"
    assert visual_check.check_visual_answer(_choice(count, "$5$", ["$1$"], block)) is None
    clean = _table({**SIGNS, "marks": ["", "0", "0", "0", ""]}, rows=["sign"])
    assert visual_check.check_visual_answer(_choice(count, "$2$", ["$1$", "$3$"], clean)) is None
    assert visual_check.check_visual_answer(_choice(count, "$3$", ["$1$", "$2$"], clean)) \
        == "visual_key_mismatch"
    value = "Giá trị cực đại của hàm số đã cho bằng"
    assert visual_check.check_visual_answer(_choice(value, "$7$", ["$1$"], clean)) is None


def test_solver_sees_only_what_a_sign_table_shows():
    block = build_variation_table_block(
        {"function": {"class": "poly3", "expr": "x^3 - 3*x + 2"}, "rows": ["sign"]})
    lines = visual_check.figure_lines({"blocks": [block]})
    assert lines[0].startswith("Bảng xét dấu")
    assert not any("giá trị cực đại" in line or "Tiệm cận" in line for line in lines)


# --------------------------------------------------------------------------- AI option

TEXT = "Hàm số đồng biến khi đạo hàm dương và nghịch biến khi đạo hàm âm trên một khoảng."


def _ai_value(evidence, visual):
    eid = evidence[0]["id"]
    return {"stem": "Cho hàm số $y=f(x)$ có bảng biến thiên như sau. Giá trị cực đại của hàm số bằng",
            "correct_answer": "$3$",
            "distractors": [{"text": "$-1$", "misconception": "nhầm cực tiểu"},
                            {"text": "$1$", "misconception": "nhầm điểm"},
                            {"text": "$-3$", "misconception": "nhầm dấu"}],
            "explanation": "Đọc bảng biến thiên.",
            "evidence": [{"id": eid, "quote": items.quote_enums(evidence)[eid][0]}],
            "visual": visual}


def _evidence():
    from rag.generation.contracts.evidence import evidence_items

    record = {"id": "r1", "source_id": "doc-1", "section_path": ["Chương 1"], "text": TEXT,
              "source_spans": [{"start": 0, "end": len(TEXT), "source_start": 0, "source_end": len(TEXT),
                                "block_id": "b1", "section_id": "s1"}]}
    return evidence_items([record])


TASK = {"type": "single_choice", "level": "hieu", "grade": 12, "language": "vi", "subject": "Toán",
        "facts": [{"statement": "Cực trị", "kind": "property"}]}


def test_ai_manual_table_passes_the_schema_and_attaches_a_block():
    evidence = _evidence()
    visual = {"kind": "variation_table", "caption": "Bảng biến thiên",
              "table": {"xs": ["-inf", "-1", "1", "+inf"], "signs": ["+", "-", "+"],
                        "marks": ["", "0", "0", ""], "ys": ["-inf", "3", "-1", "+inf"], "sign_only": False}}
    value = _ai_value(evidence, visual)
    check(value, items.build_schema(TASK, evidence))
    item = items.validate(value, TASK, evidence)
    block = item["blocks"][0]
    assert block["id"] == "blk_ai_var" and block["origin"] == "ai_spec"
    assert block["spec"]["manual"]["ys"] == ["-inf", "3", "-1", "+inf"]
    assert visual_check.check_visual_answer(item) is None


def test_ai_manual_table_jumps_and_sign_only():
    evidence = _evidence()
    jump = {"kind": "variation_table", "caption": "",
            "table": {"xs": ["-inf", "1", "+inf"], "signs": ["-", "-"], "marks": ["", "d", ""],
                      "ys": ["2", "-inf|+inf", "2"], "sign_only": False}}
    item = items.validate(_ai_value(evidence, jump), TASK, evidence)
    assert item["blocks"][0]["spec"]["manual"]["ys"][1] == {"left": "-inf", "right": "+inf"}
    signs = {"kind": "variation_table", "caption": "",
             "table": {"xs": ["-inf", "0", "+inf"], "signs": ["-", "+"], "marks": ["", "0", ""],
                       "ys": [], "sign_only": True}}
    item = items.validate(_ai_value(evidence, signs), TASK, evidence)
    assert item["blocks"][0]["computed"]["rows"] == ["sign"]


def test_ai_inconsistent_table_is_dropped_not_the_question():
    evidence = _evidence()
    bad = {"kind": "variation_table", "caption": "",
           "table": {"xs": ["-inf", "-1", "1", "+inf"], "signs": ["+", "-", "+"],
                     "marks": ["", "0", "0", ""], "ys": ["-inf", "-3", "-1", "+inf"], "sign_only": False}}
    item = items.validate(_ai_value(evidence, bad), TASK, evidence)
    assert "blocks" not in item
    no_pipe = {**bad, "table": {**bad["table"], "marks": ["", "d", "0", ""], "ys": ["-inf", "3", "-1", "+inf"]}}
    assert "blocks" not in items.validate(_ai_value(evidence, no_pipe), TASK, evidence)


def test_function_table_defaults_stay_out_of_the_spec():
    block = build_variation_table_block({"function": {"class": "poly3", "expr": "x^3 - 3*x"}})
    assert block["spec"] == {"function": {"class": "poly3", "expr": "x^3 - 3*x"}}
    same = build_variation_table_block(
        {"function": {"class": "poly3", "expr": "x^3 - 3*x"}, "rows": ["sign", "variation"], "fn": "y"})
    assert same["spec_hash"] == block["spec_hash"]
