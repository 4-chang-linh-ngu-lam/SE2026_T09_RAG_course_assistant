"""P0 visual fixes: plot view options, an auto window that never cuts an extremum off, and the
deterministic check of an AI item's key against the figure the engine computed from its expr."""
import itertools
import math
from types import SimpleNamespace

import pytest
from rag.generation.tasks.quiz import visual_check
from rag.generation.tasks.quiz.verify import (
    ITEM_SPECS,
    checks_verifier,
    solver_verifier,
)
from rag.visual import (
    VISUAL_ENGINE_VERSION,
    VisualContractError,
    build_function_plot_block,
    build_variation_table_block,
    describe_function_facts,
    function_facts,
    normalize_plot_view,
    validate_visual_block,
)

pytestmark = pytest.mark.unit


def _plot(expr, cls="poly3", view=None):
    spec = {"function": {"class": cls, "expr": expr}}
    if view is not None:
        spec["view"] = view
    return build_function_plot_block(spec)


# --------------------------------------------------------------------------- engine: window/view

def test_auto_window_keeps_large_extrema_inside_the_plot():
    computed = _plot("x^3 - 20*x")["computed"]
    win = computed["window"]
    extrema = [p for p in computed["points"] if p["guides"]]
    assert len(extrema) == 2  # both survive the window filter (the old ±16 clamp dropped them)
    assert all(win["y0"] < p["y"] < win["y1"] for p in extrema)
    assert len(computed["ticks"]["y"]) <= 15 and len(computed["ticks"]["x"]) <= 15


def test_integer_extrema_land_on_labelled_ticks_even_off_the_regular_step():
    computed = _plot("x^3 - 12*x")["computed"]  # extrema (±2, ∓16): y step is 5
    assert {-16.0, 16.0} <= set(computed["ticks"]["y"])
    ys = computed["ticks"]["y"]
    assert all(b - a > 1.0 for a, b in itertools.pairwise(ys))  # no colliding labels such as 15 and 16


def test_view_hides_asymptotes_guides_or_points_and_is_bound_by_the_spec_hash():
    full = _plot("(2*x + 1)/(x - 1)", "rat_11")
    hidden = _plot("(2*x + 1)/(x - 1)", "rat_11", {"asymptotes": False})
    assert full["computed"]["asymptotes"] and hidden["computed"]["asymptotes"] == []
    assert hidden["spec"]["view"] == {"asymptotes": False}
    assert hidden["spec_hash"] != full["spec_hash"]

    no_guides = _plot("x^3 - 3*x", view={"guides": False})["computed"]["points"]
    assert no_guides and not any(p["guides"] for p in no_guides)
    assert _plot("x^3 - 3*x", view={"key_points": False})["computed"]["points"] == []


def test_default_view_is_canonical_auto():
    assert normalize_plot_view({"asymptotes": True, "guides": True}) == "auto"
    assert _plot("x^3 - 3*x", view={"key_points": True})["spec"]["view"] == "auto"


def test_custom_window_is_used_as_is():
    block = _plot("x^3 - 3*x", view={"window": {"x0": -3, "x1": 3, "y0": -4, "y1": 4}})
    assert block["computed"]["window"] == {"x0": -3.0, "x1": 3.0, "y0": -4.0, "y1": 4.0}
    assert block["spec"]["view"]["window"]["x0"] == -3.0


@pytest.mark.parametrize("view", [
    "zoom", {"labels": True}, {"guides": "no"},
    {"window": {"x0": 1, "x1": 1.5, "y0": 0, "y1": 4}},
    {"window": {"x0": -100, "x1": 0, "y0": 0, "y1": 4}},
    {"window": {"x0": 0, "x1": 4}},
])
def test_invalid_views_are_rejected(view):
    with pytest.raises(VisualContractError):
        _plot("x^3 - 3*x", view=view)


def test_contract_rejects_a_non_canonical_stored_view():
    block = _plot("x^3 - 3*x", view={"asymptotes": False})
    forged = {**block, "spec": {**block["spec"], "view": {"asymptotes": False, "guides": True}}}
    with pytest.raises(VisualContractError):
        validate_visual_block(forged, require_spec=True)


def test_engine_version_moved_and_old_blocks_still_validate():
    block = _plot("x^3 - 3*x")
    assert block["engine"]["version"] == VISUAL_ENGINE_VERSION == "1.1.0"
    # A block stored by engine 1.0.0 keeps validating: the hash binds its own engine version.
    from rag.visual import compute_spec_hash

    old = {**block, "engine": {"name": "lumi-visual", "version": "1.0.0"},
           "spec_hash": compute_spec_hash("function_plot", block["spec"], engine_version="1.0.0")}
    assert validate_visual_block(old, require_spec=True)["engine"]["version"] == "1.0.0"


# --------------------------------------------------------------------------- engine: facts

def test_function_facts_cubic():
    facts = function_facts({"function": {"class": "poly3", "expr": "x^3 - 3*x + 2"}})
    assert [(i["a"], i["b"]) for i in facts["increasing"]] == [(-math.inf, -1.0), (1.0, math.inf)]
    assert [(i["a"], i["b"]) for i in facts["decreasing"]] == [(-1.0, 1.0)]
    assert [(p["x"], p["y"]) for p in facts["maxima"]] == [(-1.0, 4.0)]
    assert [(p["x"], p["y"]) for p in facts["minima"]] == [(1.0, 0.0)]


def test_function_facts_merges_a_stationary_point_but_never_a_pole():
    cube = function_facts({"function": {"class": "poly3", "expr": "x^3"}})
    assert [(i["a"], i["b"]) for i in cube["increasing"]] == [(-math.inf, math.inf)]
    assert cube["maxima"] == cube["minima"] == []
    rat = function_facts({"function": {"class": "rat_11", "expr": "(2*x + 1)/(x - 1)"}})
    assert [(i["a"], i["b"]) for i in rat["decreasing"]] == [(-math.inf, 1.0), (1.0, math.inf)]
    assert rat["vertical_asymptotes"] == [1.0] and rat["horizontal_asymptotes"] == [2.0]


def test_function_facts_oblique_asymptote_text():
    facts = function_facts({"function": {"class": "rat_21", "expr": "(x^2 + 1)/(x - 1)"}})
    assert facts["oblique_asymptotes"] == [(1.0, 1.0)]
    assert "Tiệm cận xiên: $y = x + 1$." in describe_function_facts(facts)


# --------------------------------------------------------------------------- answer check

def _table(expr="x^3 - 3*x + 2", cls="poly3"):
    return build_variation_table_block({"function": {"class": cls, "expr": expr}})


def _choice(stem, key, distractors, block=None):
    return {"type": "single_choice", "stem": stem, "correct_answer": key,
            "distractors": [{"text": d} for d in distractors],
            "explanation": "Dựa vào bảng biến thiên.", "blocks": [block or _table()]}


INC = "Cho hàm số $y=f(x)$ có bảng biến thiên như sau. Hàm số đã cho đồng biến trên khoảng nào dưới đây?"


def test_correct_key_passes():
    item = _choice(INC, "$(1; +\\infty)$", ["$(-1; 1)$", "$(-2; 2)$", "$(0; 4)$"])
    assert visual_check.check_visual_answer(item) is None


def test_wrong_key_is_rejected():
    item = _choice(INC, "$(-1; 1)$", ["$(1; 2)$", "$(-2; 2)$", "$(0; 4)$"])
    assert visual_check.check_visual_answer(item) == "visual_key_mismatch"


def test_a_distractor_inside_a_monotonic_interval_is_a_second_answer():
    item = _choice(INC, "$(1; +\\infty)$", ["$(-\\infty; -2)$", "$(-1; 1)$", "$(0; 4)$"])
    assert visual_check.check_visual_answer(item) == "visual_distractor_true"


def test_whole_real_line_and_closed_ends():
    cube = build_variation_table_block({"function": {"class": "poly3", "expr": "x^3 + 1"}})
    assert visual_check.check_visual_answer(_choice(INC, "$\\mathbb{R}$", ["$(-\\infty; 0)$"], cube)) \
        == "visual_distractor_true"
    dec = INC.replace("đồng biến", "nghịch biến")
    assert visual_check.check_visual_answer(_choice(dec, "$[-1; 1]$", ["$(0; 2)$", "$(1; 3)$"])) is None
    rat = _table("(2*x + 1)/(x - 1)", "rat_11")
    # A closed end on the pole is never inside a monotonic interval.
    assert visual_check.check_visual_answer(_choice(dec, "$(-\\infty; 1]$", ["$(0; 2)$"], rat)) \
        == "visual_key_mismatch"


@pytest.mark.parametrize(("stem", "key", "distractors", "expected"), [
    ("Giá trị cực đại của hàm số đã cho bằng", "$4$", ["$0$", "$-1$", "$2$"], None),
    ("Giá trị cực đại của hàm số đã cho bằng", "$0$", ["$4$", "$-1$", "$2$"], "visual_key_mismatch"),
    ("Hàm số đã cho đạt cực tiểu tại", "$x = 1$", ["$x = -1$", "$x = 0$", "$x = 4$"], None),
    ("Điểm cực đại của đồ thị hàm số đã cho là", "$(-1; 4)$", ["$(1; 0)$", "$(4; -1)$", "$(0; 2)$"], None),
    ("Điểm cực đại của đồ thị hàm số đã cho là", "$(1; 0)$", ["$(-1; 4)$", "$(4; -1)$"], "visual_key_mismatch"),
    ("Hàm số đã cho có bao nhiêu điểm cực trị?", "$2$", ["$1$", "$3$", "$0$"], None),
    ("Hàm số đã cho có bao nhiêu điểm cực trị?", "$3$", ["$1$", "$2$", "$0$"], "visual_key_mismatch"),
])
def test_extremum_questions(stem, key, distractors, expected):
    assert visual_check.check_visual_answer(_choice(stem, key, distractors)) == expected


def test_asymptote_questions():
    rat = _table("(2*x + 1)/(x - 1)", "rat_11")
    assert visual_check.check_visual_answer(
        _choice("Tiệm cận đứng của đồ thị hàm số đã cho là", "$x = 1$", ["$x = 2$", "$x = -1$"], rat)) is None
    assert visual_check.check_visual_answer(
        _choice("Tiệm cận ngang của đồ thị hàm số đã cho là", "$y = 1$", ["$y = 2$", "$y = -1$"], rat)) \
        == "visual_key_mismatch"
    oblique = _table("(x^2 + 1)/(x - 1)", "rat_21")
    assert visual_check.check_visual_answer(
        _choice("Tiệm cận xiên của đồ thị hàm số là", "$y = x + 1$", ["$y = x - 1$", "$y = 2x$"], oblique)) is None
    assert visual_check.check_visual_answer(
        _choice("Tiệm cận xiên của đồ thị hàm số là", "$y = 2x + 1$", ["$y = x + 1$"], oblique)) \
        == "visual_key_mismatch"


@pytest.mark.parametrize("stem", [
    "Hàm số $y = f(x+1)$ đồng biến trên khoảng nào dưới đây?",
    "Hàm số $g(x) = f(x) - 2$ đồng biến trên khoảng nào dưới đây?",
    "Hàm số $y = |f(x)|$ đồng biến trên khoảng nào dưới đây?",
    "Hàm số $f'(x)$ đồng biến trên khoảng nào dưới đây?",
    "Hàm số không đồng biến trên khoảng nào dưới đây?",
    "Có bao nhiêu giá trị của tham số $m$ để phương trình $f(x)=m$ có ba nghiệm?",
    "Khẳng định nào sau đây sai?",
])
def test_questions_about_something_else_get_no_verdict(stem):
    item = _choice(stem, "$(-1; 1)$", ["$(1; 2)$", "$(-\\infty; -2)$"])
    assert visual_check.check_visual_answer(item) is None


def test_unreadable_options_get_no_verdict():
    item = _choice(INC, "Khoảng $(-\\infty; -1)$ và $(1; +\\infty)$", ["Hàm số không đơn điệu", "$(-1; 1) \\cup (2; 3)$"])
    assert visual_check.check_visual_answer(item) is None


def test_claim_options_are_checked_one_by_one():
    stem = "Cho hàm số $y=f(x)$ có bảng biến thiên như sau. Mệnh đề nào dưới đây đúng?"
    good = _choice(stem, "Hàm số đạt cực đại tại $x = -1$.",
                   ["Hàm số đồng biến trên khoảng $(-1; 1)$.", "Giá trị cực tiểu của hàm số bằng $2$."])
    assert visual_check.check_visual_answer(good) is None
    two_true = _choice(stem, "Hàm số đạt cực đại tại $x = -1$.", ["Hàm số nghịch biến trên khoảng $(0; 1)$."])
    assert visual_check.check_visual_answer(two_true) == "visual_distractor_true"


def test_true_false_statements():
    item = {"type": "true_false_4", "context": "Cho hàm số $y=f(x)$ có bảng biến thiên như sau.",
            "statements": [
                {"text": "Hàm số đồng biến trên khoảng $(1; +\\infty)$.", "truth": True},
                {"text": "Giá trị cực tiểu của hàm số bằng $0$.", "truth": True},
                {"text": "Hàm số nghịch biến trên khoảng $(-2; 0)$.", "truth": False},
                {"text": "Đồ thị hàm số cắt trục hoành tại hai điểm phân biệt.", "truth": True},
            ], "blocks": [_table()]}
    assert visual_check.check_visual_answer(item) is None
    item["statements"][1]["truth"] = False
    assert visual_check.check_visual_answer(item) == "visual_statement_mismatch"


def test_short_answer_number():
    item = {"type": "short_answer", "stem": "Giá trị cực đại của hàm số đã cho bằng bao nhiêu?",
            "answer": {"kind": "number", "value": "4", "value_number": 4.0}, "blocks": [_table()]}
    assert visual_check.check_visual_answer(item) is None
    item["answer"] = {"kind": "number", "value": "2", "value_number": 2.0}
    assert visual_check.check_visual_answer(item) == "visual_key_mismatch"


def test_items_without_an_engine_math_figure_are_untouched():
    item = _choice(INC, "$(-1; 1)$", ["$(1; 2)$"])
    item["blocks"] = [{**item["blocks"][0], "placement": "solution"}]
    assert visual_check.check_visual_answer(item) is None
    item["blocks"] = []
    assert visual_check.check_visual_answer(item) is None


# --------------------------------------------------------------------------- verifier wiring

def _ctx():
    return SimpleNamespace(evidence=[{"text": "Hàm số bậc ba có hai điểm cực trị."}], task_input={}, seed=7)


def test_checks_verifier_rejects_and_retry_explains():
    item = _choice(INC, "$(-1; 1)$", ["$(1; 2)$", "$(-2; 2)$", "$(0; 4)$"])
    verdict = checks_verifier(item, _ctx())
    assert verdict.reject == "visual_key_mismatch"
    hint = ITEM_SPECS["single_choice"].retry_hint("visual_key_mismatch")
    assert hint and "expr" in hint
    assert ITEM_SPECS["true_false_4"].retry_hint("visual_statement_mismatch")
    assert ITEM_SPECS["single_choice"].retry_hint("visual_distractor_true")


def test_solver_reads_the_figure_description():
    item = _choice(INC, "$(1; +\\infty)$", ["$(-1; 1)$", "$(-2; 2)$", "$(0; 4)$"])
    seen = {}

    def run(spec, task_input, evidence):
        seen["question"] = task_input["question"]
        seen["messages"] = spec.build_messages(task_input, evidence)
        return SimpleNamespace(ok=False)

    ctx = SimpleNamespace(evidence=[{"text": "Hàm số bậc ba."}], task_input={}, seed=3, run=run)
    solver_verifier(item, ctx)
    figure = seen["question"]["figure"]
    assert any("cực đại tại $x = -1$" in line for line in figure)
    assert "figure" in seen["messages"][0]["content"]


def test_solver_question_has_no_figure_without_a_visual():
    item = _choice(INC, "$(1; +\\infty)$", ["$(-1; 1)$"])
    item["blocks"] = []
    seen = {}

    def run(spec, task_input, evidence):
        seen["question"] = task_input["question"]
        return SimpleNamespace(ok=False)

    solver_verifier(item, SimpleNamespace(evidence=[{"text": "x"}], task_input={}, seed=3, run=run))
    assert "figure" not in seen["question"]
