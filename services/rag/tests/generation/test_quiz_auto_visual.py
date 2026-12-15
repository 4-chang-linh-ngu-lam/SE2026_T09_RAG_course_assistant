"""AI auto-visual: quiz items for Toán / Hóa may carry an engine-built visual block.

The model only names a function class + ASCII expression or a dictionary id / SMILES; the block
is computed by ``rag.visual`` and a bad spec drops the visual, never the question (fail-soft).
"""

import sys

import pytest

from rag.generation.contracts.errors import ContractError
from rag.generation.contracts.evidence import evidence_items
from rag.generation.contracts.schema_subset import SchemaViolation, check
from rag.generation.tasks.quiz import items, review
from rag.generation.tasks.quiz.checks import find_external_reference_issues
from rag.visual import CHEM_DICTIONARY, validate_visual_block

TEXT = (
    "Hàm số bậc ba có hai điểm cực trị khi đạo hàm đổi dấu hai lần trên tập xác định. "
    "Hàm phân thức bậc hai trên bậc nhất có tiệm cận đứng và tiệm cận xiên. "
    "Axit lactic có nhóm hiđroxyl và nhóm cacboxyl trong phân tử."
)
TABLE_TEXT = (
    "Bảng 2. Dân số Việt Nam (triệu người)\n"
    "| Năm | 2000 | 2010 | 2020 |\n"
    "| --- | --- | --- | --- |\n"
    "| Dân số | 77,6 | 87,1 | 97,6 |\n"
    "Dân số nước ta tăng liên tục."
)
ITEM_TYPES = ("single_choice", "multiple_choice", "true_false_4", "short_answer", "short_essay")
BUILDERS = (items.build_schema, items.build_schema_v2)
MATH_CLASSES = ["poly3", "poly4_even", "rat_11", "rat_21"]
TABLE_STEM = "Cho bảng biến thiên sau. Hàm số nghịch biến trên khoảng nào?"
GRAPH_STEM = "Quan sát đồ thị sau. Hàm số đồng biến trên khoảng nào?"
CHEM_STEM = "Quan sát hình sau. Hợp chất này thuộc loại hợp chất nào?"


def _evidence(text=TEXT):
    record = {
        "id": "r1",
        "source_id": "doc-1",
        "section_path": ["Chương 1"],
        "text": text,
        "source_spans": [
            {"start": 0, "end": len(text), "source_start": 0, "source_end": len(text),
             "block_id": "b1", "section_id": "s1"}
        ],
    }
    return evidence_items([record])


def _task(subject="Toán", item_type="single_choice", **extra):
    task = {"type": item_type, "level": "hieu", "grade": 12, "language": "vi",
            "facts": [{"statement": "Tính chất của hàm số", "kind": "property"}], **extra}
    if subject is not None:
        task["subject"] = subject
    return task


def _choice_value(evidence, stem, *, sentence_ids, **extra):
    if sentence_ids:
        cite = {"cite": [next(iter(items.sentence_id_index(evidence)[1]))]}
    else:
        eid = evidence[0]["id"]
        cite = {"evidence": [{"id": eid, "quote": items.quote_enums(evidence)[eid][0]}]}
    return {
        "stem": stem,
        "correct_answer": "Khoảng $(-1; 1)$",
        "distractors": [
            {"text": "Khoảng $(1; +\\infty)$", "misconception": "nhầm khoảng đồng biến"},
            {"text": "Khoảng $(-\\infty; -1)$", "misconception": "nhầm dấu đạo hàm"},
            {"text": "Khoảng $(-2; 0)$", "misconception": "đọc sai điểm cực trị"},
        ],
        "explanation": "Đạo hàm âm trên khoảng này nên hàm số nghịch biến.",
        **cite,
        **extra,
    }


def _validate(value, task, evidence, *, sentence_ids):
    fn = items.validate_v2 if sentence_ids else items.validate
    return fn(value, task, evidence)


def _branches(schema):
    return schema.get("oneOf", [schema])


# --- subject detection ---------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize(
    ("subject", "domain"),
    [
        ("Toán", "math"), ("Toán học", "math"), ("toán 12", "math"), ("Mathematics", "math"),
        ("Hóa học", "chem"), ("Hoá học", "chem"), ("Hóa", "chem"), ("Chemistry", "chem"),
        ("Lịch sử", None), ("Ngữ văn", None), ("Vật lí", None), ("Sinh học", None),
        ("Địa lí", None), ("Khoa học tự nhiên", None), ("", None), ("   ", None), (None, None),
        (123, None),
    ],
)
def test_visual_subject_domain(subject, domain):
    assert items._visual_subject_domain(subject) == domain


# --- prompt rules --------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("sentence_ids", [False, True])
def test_prompt_carries_the_visual_rule_only_for_math_and_chem(sentence_ids):
    evidence = _evidence()
    build = items.build_messages_v2 if sentence_ids else items.build_messages
    math = build(_task("Toán"), evidence)[0]["content"]
    assert "VISUAL OPTION (Toán)" in math and "VISUAL OPTION (Hóa" not in math
    for needle in ("poly3", "poly4_even", "rat_11", "rat_21", "bảng biến thiên sau", "đồ thị sau",
                   "set visual to null"):
        assert needle in math
    chem = build(_task("Hóa học"), evidence)[0]["content"]
    assert "VISUAL OPTION (Hóa học)" in chem and "VISUAL OPTION (Toán)" not in chem
    for needle in ("chem_structure", "dict_id", "smiles", "expected_formula", "hình sau",
                   "set visual to null"):
        assert needle in chem
    for subject in ("Lịch sử", "Ngữ văn", "Vật lí", None):
        assert "VISUAL OPTION" not in build(_task(subject), evidence)[0]["content"]


# --- schema --------------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("build", BUILDERS)
@pytest.mark.parametrize("item_type", ITEM_TYPES)
@pytest.mark.parametrize("subject", ["Toán", "Toán học", "Mathematics"])
def test_math_schema_has_an_optional_visual_property(build, item_type, subject):
    schema = build(_task(subject, item_type), _evidence())
    for branch in _branches(schema):
        assert "visual" in branch["properties"]
        assert "visual" not in branch["required"]
        null, spec, manual = branch["properties"]["visual"]["oneOf"]
        assert null == {"type": "null"}
        assert spec["additionalProperties"] is False
        assert spec["required"] == ["kind", "function_class", "expr", "caption"]
        assert manual["properties"]["kind"] == {"const": "variation_table"}
        assert manual["required"] == ["kind", "table", "caption"]
        props = spec["properties"]
        assert props["kind"]["enum"] == ["variation_table", "function_plot"]
        assert props["function_class"]["enum"] == MATH_CLASSES
        assert props["expr"]["maxLength"] == 120


@pytest.mark.unit
@pytest.mark.parametrize("build", BUILDERS)
@pytest.mark.parametrize("item_type", ITEM_TYPES)
@pytest.mark.parametrize("subject", ["Hóa học", "Hoá học", "Chemistry"])
def test_chem_schema_has_an_optional_visual_property(build, item_type, subject):
    schema = build(_task(subject, item_type), _evidence())
    for branch in _branches(schema):
        assert "visual" in branch["properties"]
        assert "visual" not in branch["required"]
        null, spec = branch["properties"]["visual"]["oneOf"]
        assert null == {"type": "null"}
        assert spec["additionalProperties"] is False
        props = spec["properties"]
        assert props["kind"] == {"const": "chem_structure"}
        assert props["dict_id"]["enum"] == ["", *CHEM_DICTIONARY]
        assert props["smiles"]["maxLength"] <= 120


@pytest.mark.unit
def test_visual_reaches_every_branch_of_a_one_of_schema():
    # v1 multiple_choice is a ``oneOf`` over the number of correct answers.
    schema = items.build_schema(_task("Toán", "multiple_choice"), _evidence())
    assert len(schema["oneOf"]) == 2
    assert all("visual" in branch["properties"] for branch in schema["oneOf"])


@pytest.mark.unit
@pytest.mark.parametrize("build", BUILDERS)
@pytest.mark.parametrize("item_type", ITEM_TYPES)
@pytest.mark.parametrize(
    "subject", ["Lịch sử", "Ngữ văn", "Vật lí", "Sinh học", "Địa lí", "Khoa học tự nhiên", "", None]
)
def test_other_subjects_keep_the_exact_old_schema_and_prompt(build, item_type, subject):
    evidence = _evidence()
    task = _task(subject, item_type)
    schema = build(task, evidence)
    assert all("visual" not in branch["properties"] for branch in _branches(schema))
    # Backward compatibility: identical to a task that never named a subject.
    assert schema == build(_task(None, item_type), evidence)
    for messages in (items.build_messages, items.build_messages_v2):
        assert "VISUAL OPTION" not in messages(task, evidence)[0]["content"]


@pytest.mark.unit
def test_schema_accepts_null_or_a_valid_visual_and_rejects_anything_else():
    evidence = _evidence()
    value = _choice_value(evidence, TABLE_STEM, sentence_ids=True)
    math = items.build_schema_v2(_task("Toán"), evidence)
    check(value, math)
    check({**value, "visual": None}, math)
    good = {"kind": "variation_table", "function_class": "rat_21", "expr": "(x^2 + 1)/(x - 1)",
            "caption": "Bảng biến thiên"}
    check({**value, "visual": good}, math)
    for bad in (
        {**good, "function_class": "cubic"},
        {**good, "kind": "chem_structure"},
        {**good, "extra": 1},
        {k: v for k, v in good.items() if k != "expr"},
        {**good, "expr": ""},
        {**good, "expr": "x" * 121},
        "bảng",
    ):
        with pytest.raises(SchemaViolation):
            check({**value, "visual": bad}, math)

    chem = items.build_schema_v2(_task("Hóa học"), evidence)
    ok = {"kind": "chem_structure", "dict_id": "chem:lactic_acid", "smiles": "",
          "expected_formula": "C3H6O3", "caption": ""}
    check({**value, "visual": ok}, chem)
    check({**value, "visual": {**ok, "dict_id": ""}}, chem)
    for bad in ({**ok, "dict_id": "chem:unobtainium"}, {**ok, "kind": "variation_table"},
                {**ok, "smiles": "C" * 121}):
        with pytest.raises(SchemaViolation):
            check({**value, "visual": bad}, chem)


# --- validate / validate_v2 ----------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.parametrize("sentence_ids", [False, True])
def test_valid_variation_table_spec_attaches_an_engine_block(sentence_ids):
    evidence = _evidence()
    visual = {"kind": "variation_table", "function_class": "rat_21",
              "expr": "(x^2 + 1)/(x - 1)", "caption": "Bảng biến thiên của hàm số"}
    value = _choice_value(evidence, TABLE_STEM, sentence_ids=sentence_ids, visual=visual)
    item = _validate(value, _task("Toán"), evidence, sentence_ids=sentence_ids)

    assert [b["kind"] for b in item["blocks"]] == ["variation_table"]
    block = item["blocks"][0]
    assert block["origin"] == "ai_spec"
    assert block["placement"] == "stem"
    assert block["id"] == "blk_ai_var"
    assert block["caption"] == "Bảng biến thiên của hàm số"
    assert block["spec"]["function"] == {"class": "rat_21", "expr": "(x^2 + 1)/(x - 1)"}
    assert "d" in block["computed"]["d_marks"]  # vertical asymptote x = 1
    assert validate_visual_block(block, require_spec=True)["spec_hash"] == block["spec_hash"]
    # "bảng biến thiên sau" now points at something the student sees.
    assert find_external_reference_issues(item) == []
    bare = {k: v for k, v in item.items() if k != "blocks"}
    assert find_external_reference_issues(bare) == ["missing_document_context"]


@pytest.mark.unit
@pytest.mark.parametrize("sentence_ids", [False, True])
@pytest.mark.parametrize(
    ("function_class", "expr"),
    [("rat_11", "(2*x + 1)/(x - 1)"), ("poly4_even", "x^4 - 2*x^2 + 1"), ("poly3", "x^3 - 3*x + 2")],
)
def test_valid_function_plot_spec_attaches_an_engine_block(sentence_ids, function_class, expr):
    evidence = _evidence()
    visual = {"kind": "function_plot", "function_class": function_class, "expr": expr, "caption": ""}
    value = _choice_value(evidence, GRAPH_STEM, sentence_ids=sentence_ids, visual=visual)
    item = _validate(value, _task("Toán"), evidence, sentence_ids=sentence_ids)

    block = item["blocks"][0]
    assert [b["kind"] for b in item["blocks"]] == ["function_plot"]
    assert (block["origin"], block["placement"], block["id"]) == ("ai_spec", "stem", "blk_ai_fun")
    assert block["spec"]["function"] == {"class": function_class, "expr": expr}
    assert block["computed"]["segments"]
    validate_visual_block(block, require_spec=True)
    assert find_external_reference_issues(item) == []
    bare = {k: v for k, v in item.items() if k != "blocks"}
    assert find_external_reference_issues(bare) == ["missing_visual_reference"]


@pytest.mark.unit
@pytest.mark.parametrize("sentence_ids", [False, True])
def test_function_spec_may_be_nested_under_spec_function(sentence_ids):
    evidence = _evidence()
    visual = {"kind": "function_plot",
              "spec": {"function": {"class": "poly3", "expr": "x^3 - 3*x + 2"}}}
    value = _choice_value(evidence, GRAPH_STEM, sentence_ids=sentence_ids, visual=visual)
    item = _validate(value, _task("Toán"), evidence, sentence_ids=sentence_ids)
    assert item["blocks"][0]["spec"]["function"] == {"class": "poly3", "expr": "x^3 - 3*x + 2"}


@pytest.mark.unit
@pytest.mark.parametrize("sentence_ids", [False, True])
@pytest.mark.parametrize(
    ("visual", "formula"),
    [
        ({"dict_id": "chem:lactic_acid", "smiles": "", "expected_formula": "C3H6O3"}, "C3H6O3"),
        ({"dict_id": "", "smiles": "Clc1ccccc1", "expected_formula": "C6H5Cl"}, "C6H5Cl"),
        ({"dict_id": "", "smiles": "CCC=O", "expected_formula": ""}, "C3H6O"),
    ],
)
def test_valid_chem_spec_attaches_an_engine_block(sentence_ids, visual, formula):
    evidence = _evidence()
    visual = {"kind": "chem_structure", "caption": "Công thức cấu tạo", **visual}
    value = _choice_value(evidence, CHEM_STEM, sentence_ids=sentence_ids, visual=visual)
    item = _validate(value, _task("Hóa học"), evidence, sentence_ids=sentence_ids)

    assert [b["kind"] for b in item["blocks"]] == ["chem_structure"]
    block = item["blocks"][0]
    assert (block["origin"], block["placement"], block["id"]) == ("ai_spec", "stem", "blk_ai_chem")
    assert block["computed"]["formula"] == formula
    assert block["caption"] == "Công thức cấu tạo"
    validate_visual_block(block, require_spec=True)
    assert find_external_reference_issues(item) == []
    bare = {k: v for k, v in item.items() if k != "blocks"}
    assert find_external_reference_issues(bare) == ["missing_visual_reference"]


@pytest.mark.unit
@pytest.mark.parametrize("sentence_ids", [False, True])
def test_visual_block_joins_an_evidence_table_in_blocks(sentence_ids):
    evidence = _evidence(TABLE_TEXT)
    visual = {"kind": "function_plot", "function_class": "poly3", "expr": "x^3 - 3*x + 2",
              "caption": ""}
    value = _choice_value(evidence, "Cho bảng số liệu sau và đồ thị sau. Chọn khoảng đúng.",
                          sentence_ids=sentence_ids, table="T1", visual=visual)
    item = _validate(value, _task("Toán"), evidence, sentence_ids=sentence_ids)
    assert [b["kind"] for b in item["blocks"]] == ["table", "function_plot"]
    assert len(item["blocks"]) <= 3


@pytest.mark.unit
@pytest.mark.parametrize("sentence_ids", [False, True])
@pytest.mark.parametrize("visual", [None, "đồ thị sau", ["poly3"], 7, {}, {"kind": "pie_chart"}])
def test_absent_or_unusable_visual_changes_nothing(sentence_ids, visual):
    evidence = _evidence()
    plain = _choice_value(evidence, "Hàm số nào sau đây nghịch biến trên khoảng đã cho?",
                          sentence_ids=sentence_ids)
    baseline = _validate(plain, _task("Toán"), evidence, sentence_ids=sentence_ids)
    assert "blocks" not in baseline
    with_visual = _validate({**plain, "visual": visual}, _task("Toán"), evidence,
                            sentence_ids=sentence_ids)
    assert with_visual == baseline


BAD_MATH_VISUALS = [
    ("function_plot", "poly3", "(((x+1)^4)^4)^4"),  # nested-power DoS
    ("variation_table", "poly3", "(((x+1)^4)^4)^4"),
    ("function_plot", "poly3", "x^2 + 1"),  # wrong class
    ("variation_table", "poly4_even", "x^4 + x^3 + 1"),
    ("variation_table", "rat_11", "(x^2 - 1)/(x - 1)"),
    ("variation_table", "cubic", "x^3 - x"),  # unknown class
    ("function_plot", "poly3", "__import__('os').system('id')"),
    ("function_plot", "poly3", "x^(1+1)"),
    ("function_plot", "poly3", "99*x^3"),  # coefficient out of range
    ("function_plot", "poly3", ""),
]
BAD_CHEM_VISUALS = [
    {"dict_id": "", "smiles": "CC(C)(C)(C)C", "expected_formula": ""},  # pentavalent carbon
    {"dict_id": "", "smiles": "CCO", "expected_formula": "C3H8O"},  # formula mismatch
    {"dict_id": "chem:lactic_acid", "smiles": "", "expected_formula": "C2H6O"},
    {"dict_id": "chem:unobtainium", "smiles": "", "expected_formula": ""},
    {"dict_id": "", "smiles": "C%10CC%10", "expected_formula": ""},
    {"dict_id": "", "smiles": "C1CC1C1CC1C1CC1", "expected_formula": ""},  # unsupported rings
    {"dict_id": "", "smiles": "", "expected_formula": ""},  # nothing to draw
    {"dict_id": "", "smiles": "[Xe]", "expected_formula": ""},
]


@pytest.mark.unit
@pytest.mark.parametrize("sentence_ids", [False, True])
@pytest.mark.parametrize(("kind", "function_class", "expr"), BAD_MATH_VISUALS)
def test_invalid_math_spec_is_dropped_without_failing_the_question(
    sentence_ids, kind, function_class, expr
):
    evidence = _evidence()
    visual = {"kind": kind, "function_class": function_class, "expr": expr, "caption": ""}
    plain = _choice_value(evidence, GRAPH_STEM, sentence_ids=sentence_ids)
    item = _validate({**plain, "visual": visual}, _task("Toán"), evidence, sentence_ids=sentence_ids)
    assert "blocks" not in item
    assert item == _validate(plain, _task("Toán"), evidence, sentence_ids=sentence_ids)
    # The stem still points at a graph that is not there: the gate flags it.
    assert find_external_reference_issues(item) == ["missing_visual_reference"]


@pytest.mark.unit
@pytest.mark.parametrize("sentence_ids", [False, True])
@pytest.mark.parametrize("spec", BAD_CHEM_VISUALS)
def test_invalid_chem_spec_is_dropped_without_failing_the_question(sentence_ids, spec):
    evidence = _evidence()
    visual = {"kind": "chem_structure", "caption": "", **spec}
    plain = _choice_value(evidence, CHEM_STEM, sentence_ids=sentence_ids)
    item = _validate({**plain, "visual": visual}, _task("Hóa học"), evidence,
                     sentence_ids=sentence_ids)
    assert "blocks" not in item
    assert item == _validate(plain, _task("Hóa học"), evidence, sentence_ids=sentence_ids)
    assert find_external_reference_issues(item) == ["missing_visual_reference"]


@pytest.mark.unit
def test_non_string_math_fields_are_dropped_not_raised():
    evidence = _evidence()
    plain = _choice_value(evidence, GRAPH_STEM, sentence_ids=True)
    for visual in (
        {"kind": "function_plot", "function_class": ["poly3"], "expr": "x^3 - x"},
        {"kind": "function_plot", "function_class": "poly3", "expr": 5},
        {"kind": "function_plot", "spec": "poly3"},
        {"kind": "function_plot", "spec": {"function": "x^3"}},
    ):
        item = _validate({**plain, "visual": visual}, _task("Toán"), evidence, sentence_ids=True)
        assert "blocks" not in item


@pytest.mark.unit
def test_missing_sympy_drops_only_the_math_visual(monkeypatch):
    import rag.visual

    # rag.visual resolves the SymPy-backed builders lazily; simulate an image without sympy.
    monkeypatch.delattr(rag.visual, "math_engine", raising=False)
    monkeypatch.setitem(sys.modules, "rag.visual.math_engine", None)
    evidence = _evidence()
    plain = _choice_value(evidence, GRAPH_STEM, sentence_ids=True)

    math = {"kind": "function_plot", "function_class": "poly3", "expr": "x^3 - 3*x + 2",
            "caption": ""}
    item = _validate({**plain, "visual": math}, _task("Toán"), evidence, sentence_ids=True)
    assert "blocks" not in item
    assert find_external_reference_issues(item) == ["missing_visual_reference"]

    chem = {"kind": "chem_structure", "dict_id": "chem:ethanol", "smiles": "",
            "expected_formula": "C2H6O", "caption": ""}
    chem_plain = _choice_value(evidence, CHEM_STEM, sentence_ids=True)
    chem_item = _validate({**chem_plain, "visual": chem}, _task("Hóa học"), evidence,
                          sentence_ids=True)
    assert [b["kind"] for b in chem_item["blocks"]] == ["chem_structure"]


@pytest.mark.unit
@pytest.mark.parametrize("sentence_ids", [False, True])
def test_item_versions_and_other_item_types_are_unchanged(sentence_ids):
    assert items.ITEM_VERSION == "quiz-item-4" and items.ITEM_VERSION_V2 == "quiz-item-5"
    evidence = _evidence()
    task = _task("Toán", "short_essay")
    cite_key = "cite" if sentence_ids else "evidence"
    value = {"stem": "Trình bày cách xét tính đơn điệu của hàm số bậc ba.",
             "rubric": "Nêu đạo hàm, xét dấu và kết luận khoảng đơn điệu.",
             "model_answer": "Tính y', lập bảng xét dấu rồi kết luận các khoảng đơn điệu.",
             cite_key: _choice_value(evidence, "x", sentence_ids=sentence_ids)[cite_key]}
    visual = {"kind": "variation_table", "function_class": "poly3", "expr": "x^3 - 3*x + 2",
              "caption": ""}
    item = _validate({**value, "visual": visual}, task, evidence, sentence_ids=sentence_ids)
    assert [b["kind"] for b in item["blocks"]] == ["variation_table"]


@pytest.mark.unit
def test_teacher_edit_accepts_engine_visual_blocks_and_caps_at_three():
    evidence = _evidence()
    plain = _validate(
        _choice_value(evidence, CHEM_STEM, sentence_ids=True),
        _task("Hóa học"),
        evidence,
        sentence_ids=True,
    )
    chem_item = _validate(
        {
            **_choice_value(evidence, CHEM_STEM, sentence_ids=True),
            "visual": {
                "kind": "chem_structure",
                "dict_id": "chem:ethanol",
                "smiles": "",
                "expected_formula": "C2H6O",
                "caption": "Công thức cấu tạo",
            },
        },
        _task("Hóa học"),
        evidence,
        sentence_ids=True,
    )
    block = chem_item["blocks"][0]
    edited = review.validate_edit(plain, {**plain, "blocks": [block]})
    assert [b["kind"] for b in edited["blocks"]] == ["chem_structure"]

    with pytest.raises(ContractError, match="edit_invalid_blocks"):
        review.validate_edit(plain, {**plain, "blocks": [block, block, block, block]})
