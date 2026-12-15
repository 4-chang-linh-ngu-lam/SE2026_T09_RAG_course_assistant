"""P1b: figures bound to an answer option (``option_id``) and engine-made distractor figures."""
import pytest
from rag.generation.contracts.errors import ContractError
from rag.generation.tasks.quiz import review
from rag.generation.tasks.quiz.tables import valid_blocks
from rag.visual import (
    VISUAL_ENGINE_VERSION,
    VisualContractError,
    build_chem_structure_block,
    build_function_plot_block,
    build_variation_table_block,
    compute_spec_hash,
    function_variants,
    rebuild_visual_block,
    validate_visual_block,
)

pytestmark = pytest.mark.unit


def _plot(expr, *, option_id=None, block_id="blk_fun_1"):
    block = build_function_plot_block({"function": {"class": "poly3", "expr": expr}},
                                      block_id=block_id, origin="teacher", placement="option")
    if option_id is not None:
        block["option_id"] = option_id
    return block


ITEM = {"type": "single_choice", "stem": "Đồ thị nào sau đây là đồ thị của hàm số $y = x^3 - 3x$?",
        "correct_answer": "Hình 1",
        "distractors": [{"text": "Hình 2"}, {"text": "Hình 3"}, {"text": "Hình 4"}]}


def test_contract_keeps_option_id_only_on_option_placement():
    block = _plot("x^3 - 3*x", option_id="answer:0")
    assert validate_visual_block(block)["option_id"] == "answer:0"
    with pytest.raises(VisualContractError):
        validate_visual_block({**block, "placement": "stem"})
    with pytest.raises(VisualContractError):
        validate_visual_block({**block, "option_id": "a b"})


def test_edit_accepts_one_figure_per_existing_option():
    blocks = [_plot("x^3 - 3*x", option_id="answer:0", block_id="k"),
              *(_plot(e, option_id=f"distractor:{i}", block_id=f"d{i}")
                for i, e in enumerate(["-x^3 + 3*x", "x^3 + 3*x", "x^3 - 3*x + 2"]))]
    edited = review.validate_edit(ITEM, {**ITEM, "blocks": blocks})
    assert [b["option_id"] for b in edited["blocks"]] == ["answer:0", "distractor:0", "distractor:1",
                                                         "distractor:2"]
    assert valid_blocks(blocks)  # bound figures do not count against the three-block budget
    for bad in ([*blocks[:1], _plot("x^3", option_id="answer:0", block_id="k2")],  # twice
                [_plot("x^3", option_id="distractor:3")],  # no such distractor
                [_plot("x^3", option_id="answer:1")]):  # single choice has one key
        with pytest.raises(ContractError):
            review.validate_edit(ITEM, {**ITEM, "blocks": bad})


def test_only_choice_items_take_option_figures():
    item = {"type": "short_answer", "stem": "Tính $f(1)$.", "answer": {"kind": "number", "value": "2"}}
    with pytest.raises(ContractError):
        review.validate_edit(item, {**item, "blocks": [_plot("x^3", option_id="answer:0")]})


@pytest.mark.parametrize(("cls", "expr"), [
    ("poly3", "x^3 - 3*x + 2"), ("poly4_even", "x^4 - 2*x^2 + 1"),
    ("rat_11", "(2*x + 1)/(x - 1)"), ("rat_21", "(x^2 + 1)/(x - 1)"), ("poly3", "x^3"),
])
def test_function_variants_stay_in_class_and_are_distinct(cls, expr):
    variants = function_variants({"class": cls, "expr": expr}, count=4)
    assert len(variants) == 4
    exprs = [v["function"]["expr"] for v in variants]
    assert len(set(exprs)) == 4
    for v in variants:
        assert v["function"]["class"] == cls
        block = build_function_plot_block(v)  # builds, so the class and limits hold
        assert block["computed"]["segments"]


def test_function_variants_examples():
    labels = {v["label"]: v["function"]["expr"]
              for v in function_variants({"class": "poly3", "expr": "x^3 - 3*x + 2"}, count=4)}
    assert labels["-f(x)"] == "-x^3 + 3*x - 2"
    assert labels["đổi dấu hệ số của x"] == "x^3 + 3*x + 2"
    rat = function_variants({"class": "rat_11", "expr": "(2*x + 1)/(x - 1)"}, count=2)
    assert rat[1] == {"function": {"class": "rat_11", "expr": "(2*x - 1)/(x + 1)"}, "label": "f(-x)"}
    with pytest.raises(VisualContractError):
        function_variants({"class": "poly3", "expr": "x^3"}, count=5)


# --------------------------------------------------------------------------- engine-drawn edits (M3)

def _all_kinds():
    return [
        build_variation_table_block({"function": {"class": "rat_11", "expr": "(2*x + 1)/(x - 1)"}}),
        build_variation_table_block({"manual": {"xs": ["-inf", "0", "+inf"], "signs": ["-", "+"],
                                                "marks": ["", "0", ""], "ys": ["+inf", "1", "+inf"]}}),
        _plot("x^3 - 3*x"),
        build_chem_structure_block({"dict_id": "chem:lactic_acid"}),
    ]


@pytest.mark.parametrize("block", _all_kinds(), ids=lambda b: b["kind"])
def test_rebuild_is_idempotent_for_engine_blocks(block):
    assert rebuild_visual_block(block) == validate_visual_block(block, require_spec=True)


def test_edit_redraws_a_tampered_figure_from_its_spec():
    honest = _plot("x^3 - 3*x", option_id="answer:0")
    forged = {**honest, "caption": "Hình A", "computed": {
        **honest["computed"], "points": [{"x": 0.0, "y": 9.0, "label": "", "kind": "extremum"}]}}
    validate_visual_block(forged)  # structurally fine: only the engine can tell
    edited = review.validate_edit(ITEM, {**ITEM, "blocks": [forged]})
    block = edited["blocks"][0]
    assert block["computed"] == honest["computed"]
    assert (block["caption"], block["option_id"], block["id"]) == ("Hình A", "answer:0", honest["id"])


def test_edit_refuses_a_visual_without_spec_and_upgrades_old_engine_blocks():
    plain = {k: v for k, v in _plot("x^3 - 3*x").items() if k not in ("spec", "engine")}
    with pytest.raises(ContractError):
        review.validate_edit(ITEM, {**ITEM, "blocks": [plain]})
    old = _plot("x^3 - 3*x")
    old = {**old, "engine": {**old["engine"], "version": "1.0.0"},
           "spec_hash": compute_spec_hash("function_plot", old["spec"], engine_version="1.0.0")}
    redrawn = review.validate_edit(ITEM, {**ITEM, "blocks": [old]})["blocks"][0]
    assert redrawn["engine"]["version"] == VISUAL_ENGINE_VERSION
