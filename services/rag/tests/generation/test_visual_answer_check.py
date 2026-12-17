"""P0 visual fixes: plot view options, an auto window that never cuts an extremum off, and the
deterministic check of an AI item's key against the figure the engine computed from its expr."""
import itertools
import math
from types import SimpleNamespace

import pytest

from rag.generation.tasks.quiz import visual_check
from rag.generation.tasks.quiz.checks import (
    deterministic_flags,
    find_external_reference_issues,
)
from rag.generation.tasks.quiz.verify import (
    ITEM_SPECS,
    checks_verifier,
    solver_verifier,
    support_verifier,
)
from rag.visual import (
    VISUAL_ENGINE_VERSION,
    VisualContractError,
    build_chem_structure_block,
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


# --------------------------------------------------------------------------- 1A+1B: support_verifier, checks, roots/segment/negation, chem

def test_support_verifier_receives_figure_lines_in_batched_and_full_modes():
    vt = _table()
    tf_item = {
        "type": "true_false_4",
        "context": "Cho hàm số $y = f(x)$ có bảng biến thiên sau.",
        "statements": [
            {"text": "Hàm số đồng biến trên $(1; +\\infty)$.", "truth": True},
            {"text": "Giá trị cực đại bằng $4$.", "truth": True},
            {"text": "Hàm số nghịch biến trên $(2; 3)$.", "truth": False},
            {"text": "Hàm số đạt cực tiểu tại $x = 0$.", "truth": False},
        ],
        "blocks": [vt],
    }

    batched_seen = {}

    def run_batched(spec, task_input, evidence):
        batched_seen["messages"] = spec.build_messages(task_input, evidence)
        return SimpleNamespace(ok=True, value={"statement_verdicts": ["entailed", "entailed", "contradicted", "contradicted"]})

    verdict_b = support_verifier(
        tf_item,
        SimpleNamespace(evidence=[{"id": "S1", "title": "Hàm số", "text": "Lý thuyết cực trị."}], task_input={"verify": "batched"}, seed=1, run=run_batched),
    )
    assert verdict_b.reject is None
    assert "cực đại tại $x = -1$" in batched_seen["messages"][1]["content"]
    assert "figure" in batched_seen["messages"][0]["content"]

    full_calls = []

    def run_full(spec, task_input, evidence):
        full_calls.append(spec.build_messages(task_input, evidence))
        return SimpleNamespace(ok=True, value="entailed" if "90" in task_input["statement"] else "contradicted")

    chem_blk = build_chem_structure_block({"dict_id": "chem:lactic_acid"})
    sc_chem = {
        "type": "single_choice",
        "stem": "Quan sát công thức cấu tạo sau. Phân tử khối của chất này là?",
        "correct_answer": "$90$",
        "distractors": [{"text": "$60$"}, {"text": "$46$"}],
        "blocks": [chem_blk],
    }
    verdict_f = support_verifier(
        sc_chem,
        SimpleNamespace(evidence=[{"id": "S1", "title": "Axit", "text": "Axit cacboxylic."}], task_input={"verify": "full"}, seed=1, run=run_full),
    )
    assert len(full_calls) == 3
    assert all("Phân tử khối: 90." in call[1]["content"] for call in full_calls)
    assert all("figure" in call[0]["content"] for call in full_calls)
    assert verdict_f.reject is None
    assert verdict_f.flags == []


def test_deterministic_flags_exempt_visual_numbers_and_ref_check_skips_solution():
    vt = _table()
    item = _choice(INC, "$4$", ["$0$", "$2$"], vt)
    # Unit text has NO number "4", but the visual figure has y_max = 4.
    flags = deterministic_flags(item, "Hàm số bậc ba có hai điểm cực trị.")
    assert "key_number_not_in_source" not in flags

    # An invented number "99" absent from both source text and visual is STILL flagged!
    invented = _choice(INC, "$99$", ["$0$", "$2$"], vt)
    assert "key_number_not_in_source" in deterministic_flags(invented, "Hàm số bậc ba có hai điểm cực trị.")

    # placement="solution" must NOT satisfy "hình sau" in the stem, whereas stem variation_table satisfies "bảng biến thiên như hình vẽ sau".
    sol_item = {
        "type": "single_choice",
        "stem": "Quan sát hình sau để chọn khoảng đồng biến.",
        "correct_answer": "$(1; +\\infty)$",
        "distractors": [{"text": "$(-1; 1)$"}],
        "blocks": [{**vt, "placement": "solution"}],
    }
    assert find_external_reference_issues(sol_item) == ["missing_visual_reference"]

    bbt_stem_ok = {
        "type": "single_choice",
        "stem": "Cho bảng biến thiên như hình vẽ sau. Hàm số đồng biến trên khoảng nào?",
        "correct_answer": "$(1; +\\infty)$",
        "distractors": [{"text": "$(-1; 1)$"}],
        "blocks": [vt],
    }
    assert find_external_reference_issues(bbt_stem_ok) == []

    plot_cue_on_bbt = {
        "type": "single_choice",
        "stem": "Quan sát đồ thị sau. Hàm số đồng biến trên khoảng nào?",
        "correct_answer": "$(1; +\\infty)$",
        "distractors": [{"text": "$(-1; 1)$"}],
        "blocks": [vt],
    }
    assert find_external_reference_issues(plot_cue_on_bbt) == ["missing_visual_reference"]


def test_variation_roots_and_segment_extrema_and_negated_stems():
    vt = _table()  # x^3 - 3x + 2 -> max 4 at -1, min 0 at 1
    assert visual_check.count_variation_roots(vt["computed"], 2.0) == 3
    assert visual_check.count_variation_roots(vt["computed"], 4.0) == 2
    assert visual_check.count_variation_roots(vt["computed"], -1.0) == 1

    rat = _table("(2*x + 1)/(x - 1)", "rat_11")  # y -> 2 at +-inf, jump at 1
    assert visual_check.count_variation_roots(rat["computed"], 2.0) == 0
    assert visual_check.count_variation_roots(rat["computed"], 1.0) == 1

    assert visual_check.check_visual_answer(
        _choice("Số nghiệm của phương trình $2f(x) - 4 = 0$ là", "$3$", ["$1$", "$2$", "$0$"], vt)
    ) is None
    assert visual_check.check_visual_answer(
        _choice("Số nghiệm của phương trình $f(x) = 4$ là", "$3$", ["$2$", "$1$"], vt)
    ) == "visual_key_mismatch"
    assert visual_check.check_visual_answer(
        _choice("Số nghiệm của phương trình $f(x) = 2$ là", "$1$", ["$0$", "$2$"], rat)
    ) == "visual_key_mismatch"
    assert visual_check.check_visual_answer(
        _choice("Số nghiệm của phương trình $f(x) = 2$ là", "$0$", ["$1$", "$2$"], rat)
    ) is None
    assert visual_check.check_visual_answer(
        _choice("Số nghiệm của phương trình $f(x) = 5$ là", "$1$", ["$2$", "$3$"], vt)
    ) is None

    # true_false_4 with an f(x) = c root count statement
    tf_roots = {
        "type": "true_false_4",
        "context": "Cho hàm số $y = f(x)$ có bảng biến thiên sau.",
        "statements": [
            {"text": "Phương trình $f(x) = 2$ có ba nghiệm phân biệt.", "truth": True},
            {"text": "Hàm số đồng biến trên $(1; +\\infty)$.", "truth": True},
            {"text": "Giá trị nhỏ nhất của hàm số trên đoạn $[-2; 2]$ bằng $0$.", "truth": True},
            {"text": "Phương trình $f(x) = 5$ vô nghiệm.", "truth": False},
        ],
        "blocks": [vt],
    }
    assert visual_check.check_visual_answer(tf_roots) is None
    tf_roots_bad = {**tf_roots, "statements": [{**tf_roots["statements"][0], "truth": False}, *tf_roots["statements"][1:]]}
    assert visual_check.check_visual_answer(tf_roots_bad) == "visual_statement_mismatch"

    # Segment extrema on function plot (x^3 - 3x + 2 on [-2; 2]: max=4, min=0; on [-2; 0]: f(-2)=-8+6+2=0, f(-1)=4, f(0)=2)
    fp = build_function_plot_block({"function": {"class": "poly3", "expr": "x^3 - 3*x + 2"}})
    assert visual_check.check_visual_answer(
        _choice("Tìm giá trị lớn nhất của hàm số trên đoạn $[-2; 2]$.", "$4$", ["$2$", "$0$", "$-2$"], fp)
    ) is None
    assert visual_check.check_visual_answer(
        _choice("Tìm giá trị nhỏ nhất của hàm số trên đoạn $[-2; 2]$.", "$2$", ["$0$", "$4$"], fp)
    ) == "visual_key_mismatch"
    assert visual_check.check_visual_answer(
        {
            "type": "short_answer",
            "stem": "Giá trị lớn nhất của hàm số trên đoạn $[0; 2]$ bằng bao nhiêu?",
            "answer": {"kind": "number", "value": "4", "value_number": 4.0},
            "blocks": [fp],
        }
    ) is None
    # Interval crossing pole in rat_11 abstains conservatively
    fp_rat = build_function_plot_block({"function": {"class": "rat_11", "expr": "(2*x + 1)/(x - 1)"}})
    assert visual_check.check_visual_answer(
        _choice("Tìm giá trị lớn nhất của hàm số trên đoạn $[0; 2]$.", "$5$", ["$3$"], fp_rat)
    ) is None

    # Negated single_choice stems
    assert visual_check.check_visual_answer(
        _choice(
            "Khẳng định nào sau đây là SAI?",
            "Hàm số đồng biến trên $(-1; 1)$.",
            ["Hàm số đạt cực đại tại $x = -1$.", "Giá trị cực tiểu bằng $0$."],
            vt,
        )
    ) is None
    assert visual_check.check_visual_answer(
        _choice(
            "Khẳng định nào sau đây là SAI?",
            "Hàm số đạt cực đại tại $x = -1$.",
            ["Hàm số nghịch biến trên $(1; 3)$."],
            vt,
        )
    ) == "visual_key_mismatch"
    assert visual_check.check_visual_answer(
        _choice(
            "Hàm số KHÔNG đồng biến trên khoảng nào dưới đây?",
            "$(-1; 1)$",
            ["$(-\\infty; -2)$", "$(1; 3)$"],
            vt,
        )
    ) is None
    assert visual_check.check_visual_answer(
        _choice(
            "Hàm số KHÔNG đồng biến trên khoảng nào dưới đây?",
            "$(1; 3)$",
            ["$(-1; 1)$"],
            vt,
        )
    ) == "visual_key_mismatch"


def test_chem_visual_answer_check_covers_formula_mass_pi_atoms_and_groups():
    lactic = build_chem_structure_block({"dict_id": "chem:lactic_acid"})  # C3H6O3, M=90, pi=1, COOH=1, OH=1
    chloro = build_chem_structure_block({"smiles": "Clc1ccccc1"})  # C6H5Cl, M=112.5, pi=3, rings=1

    assert visual_check.check_visual_answer(
        _choice("Công thức phân tử của chất sau là", r"$\ce{C3H6O3}$", [r"$\ce{C2H4O2}$", r"$\ce{C3H8O3}$"], lactic)
    ) is None
    assert visual_check.check_visual_answer(
        _choice("Công thức phân tử của chất sau là", r"$C_2H_4O_2$", [r"$C_3H_6O_3$"], lactic)
    ) == "visual_key_mismatch"
    assert visual_check.check_visual_answer(
        _choice("Phân tử khối của hợp chất sau bằng", "$90$", ["$60$", "$74$", "$46$"], lactic)
    ) is None
    assert visual_check.check_visual_answer(
        _choice("Số liên kết pi trong phân tử chất sau là", "$3$", ["$1$", "$2$", "$0$"], chloro)
    ) is None
    assert visual_check.check_visual_answer(
        _choice("Số nguyên tử hiđro trong phân tử chất sau là", "$6$", ["$5$", "$8$"], lactic)
    ) is None
    assert visual_check.check_visual_answer(
        _choice("Phân tử chất sau có bao nhiêu nhóm cacboxyl (-COOH)?", "$1$", ["$0$", "$2$"], lactic)
    ) is None
    assert visual_check.check_visual_answer(
        _choice("Phân tử chất sau có bao nhiêu nhóm chức hiđroxyl (-OH)?", "$1$", ["$0$", "$2$"], lactic)
    ) is None
    assert visual_check.check_visual_answer(
        {
            "type": "short_answer",
            "stem": "Phân tử khối của chất sau là bao nhiêu?",
            "answer": {"kind": "number", "value": "112.5", "value_number": 112.5},
            "blocks": [chloro],
        }
    ) is None
    assert visual_check.check_visual_answer(
        {
            "type": "short_answer",
            "stem": "Viết công thức phân tử của chất sau.",
            "answer": {"kind": "text", "value": "C6H5Cl"},
            "blocks": [chloro],
        }
    ) is None


def test_key_confirmed_only_when_actually_compared_with_the_figure():
    confirmed = _choice(INC, "$(1; +\\infty)$", ["$(-1; 1)$", "$(-2; 2)$", "$(0; 4)$"])
    assert visual_check.visual_answer_check(confirmed) == (None, True)
    # A stem the checker cannot interpret is not rejected, but it is not confirmed either.
    unreadable = _choice(
        "Cho hàm số $y=f(x)$ có bảng biến thiên như sau. Phát biểu nào mô tả đúng hình dạng đồ thị?",
        "Đồ thị có dạng chữ N", ["Đồ thị là đường thẳng", "Đồ thị là parabol"],
    )
    assert visual_check.visual_answer_check(unreadable) == (None, False)
    assert visual_check.has_visual_figure(unreadable)
    assert not visual_check.has_visual_figure({**unreadable, "blocks": []})
