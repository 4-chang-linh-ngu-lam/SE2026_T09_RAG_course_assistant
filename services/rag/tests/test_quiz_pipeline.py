"""Unit tests for the v2 exam generation, gating, scope, shortcut-breaker, and visual pipeline."""
from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from rag.generation.tasks.quiz.architect import ExamSlotPlan
from rag.generation.tasks.quiz.quality_gate import (
    _check_solution_hygiene,
    _is_rate_limit_error,
    _pick_anchor,
    _rounded_numeric_match,
    load_difficulty_anchors,
)
from rag.generation.tasks.quiz.exam_scope import LessonScope, parse_teacher_request
from rag.generation.tasks.quiz.insight_gen import GeneratedCandidate, _sanitize_math_text
from rag.generation.tasks.quiz.difficulty_hardener import attack_shortcut, break_shortcut
from rag.visual.exam_pdf import ExamRenderItem, build_exam_html
from rag.visual.geometry_engine import (
    convert_inline_freq_to_html_table,
    render_box_3d_svg,
    render_generic_spec_svg,
    render_pyramid_sabc_svg,
    render_sloped_roof_3d_svg,
    render_variation_table_svg,
)


def test_lesson_quiz_scope_fail_closed():
    profile, scope, summary = parse_teacher_request(
        "Tạo quiz 8 câu cuối bài mức NB-TH từ trang 1-10, cộng thêm tích phân từng phần ở phần sau",
        document_id="docA",
    )
    assert profile.preset == "lesson_quiz"
    assert profile.nb == 5 and profile.th == 3 and profile.vdc_breaker == 0
    assert scope.page_ranges == ((1, 10),)
    assert "tích phân từng phần" in scope.extra_concepts
    assert "trang 1–10" in summary

    assert scope.matches_chunk({"document_id": "docA", "page_number": 4, "text": "bất kỳ"})
    assert not scope.matches_chunk({"document_id": "docA", "page_number": 15, "text": "ngoài phạm vi"})
    assert scope.matches_chunk({"document_id": "docA", "page_number": 16, "text": "Công thức tích phân từng phần"})
    assert not scope.matches_chunk({"document_id": "docB", "page_number": 4, "text": "sai tài liệu"})


def test_topic_review_keeps_vdc_breaker():
    profile, scope, _ = parse_teacher_request("Đề ôn tập 1 chủ đề 10 câu")
    assert profile.preset == "topic_review"
    assert profile.total_questions == 10
    assert profile.vdc_breaker >= 1
    assert scope.is_unrestricted()


def test_pick_anchor_routes_all_six_vietnamese_topics():
    anchors = load_difficulty_anchors()
    assert len(anchors) >= 6
    expected = {
        "Tích phân: diện tích hình phẳng": "de01_p3_c5",
        "Không gian Oxyz: mặt phẳng, cực trị": "th_p3_c6",
        "Xác suất vòng tròn Bernoulli": "na_p3_c5",
        "Tổ hợp lập phương tô màu": "de01_p3_c4",
        "Hình học không gian: mặt cầu, hình nón, hình trụ": "geo_p3_cone_sphere",
        "Ứng dụng đạo hàm: tối ưu thực tế và chi phí": "calc_p3_deriv_optim",
    }
    for topic, anchor_id in expected.items():
        slot = ExamSlotPlan("S1", "PART_3", "short_answer", "discriminator", "van_dung_cao", topic)
        picked = _pick_anchor(slot, anchors)
        assert picked is not None
        assert picked["id"] == anchor_id, f"{topic} routed to {picked['id']} instead of {anchor_id}"


def test_hygiene_catches_self_talk_and_final_answer_mismatch():
    bad_self = GeneratedCandidate(
        "s1", "short_answer", "Đề bài", "13", "", "", True, "", "",
        compact_solution=["Bước 1...", "Chỉnh lại tọa độ để ra số đẹp: 13."],
    )
    assert _check_solution_hygiene(bad_self) != ""

    bad_ans = GeneratedCandidate(
        "s2", "short_answer", "Đề bài", "0.2288", "", "", True, "", "",
        compact_solution=["Bước 1...", "Vậy kết quả xấp xỉ 0.4578."],
    )
    assert "final_step_answer_mismatch" in _check_solution_hygiene(bad_ans)

    good = GeneratedCandidate(
        "s3", "short_answer", "Đề bài", "0.25", "", "", True, "", "",
        compact_solution=["Bước 1...", "Vậy xác suất bằng 1/4 = 0.25."],
    )
    assert _check_solution_hygiene(good) == ""

    bad_grid = GeneratedCandidate(
        "s4", "short_answer", "Đề bài", "56.97", "", "", True, "", "",
        compact_solution=["Dùng thuật toán tìm kiếm trên lưới thu được 56.97."],
    )
    assert _check_solution_hygiene(bad_grid) != ""


def test_sanitize_math_text_unwraps_numbers_and_fixes_delimiters():
    s = _sanitize_math_text(r"Cao $100\text{ cm}$, giá $40.000$ đồng. Khoảng (-inf; 5) và R \setminus \{5\}")
    assert "100 cm" in s
    assert "$100" not in s
    assert "40.000" in s and "$40.000$" not in s
    assert r"$(-\infty; 5)$" in s
    assert r"$\mathbb{R} \setminus \{5\}$" in s
    closed = _sanitize_math_text(r"Độ dài bằng $2\sqrt{53}\text{ m}.")
    assert closed.endswith(r"$2\sqrt{53}\text{ m}$.") and closed.count("$") == 2


def test_rounded_numeric_and_rate_limit_helpers():
    assert _rounded_numeric_match("0.40", "0.40314136")
    assert not _rounded_numeric_match("0.40", "0.45")
    assert _is_rate_limit_error(OSError("HTTP 429"))
    assert not _is_rate_limit_error(ValueError("bad json"))


def test_geometry_engine_classic_and_freq_table():
    bbt = render_variation_table_svg(
        x_vals=["-∞", "-1", "1", "+∞"],
        signs=["+", "−", "+"],
        y_top=["", "2", "", "+∞"],
        y_bottom=["-∞", "", "-2", ""],
        arrows=[("low", "high"), ("high", "low"), ("low", "high")],
    )
    assert "<rect" not in bbt  # open-frame BBT, no outer bounding box

    box = render_box_3d_svg()
    assert "A'" in box and "D'" in box

    pyr = render_pyramid_sabc_svg()
    assert "S" in pyr and "polyline" in pyr

    roof = render_sloped_roof_3d_svg(width=260, height=195)
    assert 'viewBox="0 0 310 230"' in roof and ">A<" in roof

    cleaned, tbl = convert_inline_freq_to_html_table("Mẫu: $[0; 30) (10); [30; 60) (25)$. Hỏi?")
    assert '<table class="freq-tbl">' in tbl
    assert "10" in tbl and "25" in tbl
    assert "[0; 30)" not in cleaned


def test_generic_spec_svg_all_three_kinds():
    fp = render_generic_spec_svg({
        "kind": "function_plot",
        "x_range": [-2, 2],
        "y_range": [-1, 4],
        "curves": [{"expr": "x**2", "label": "y = x^2", "label_x": 1.0}],
        "shade": {"a": -1, "b": 1, "upper": "1", "lower": "x**2"},
        "points": [{"x": 0, "y": 0, "label": "O"}],
    })
    assert "<polyline" in fp and "<polygon" in fp and "paint-order:stroke fill" in fp

    pc = render_generic_spec_svg({
        "kind": "polygon_circle",
        "circles": [{"center": [0, 0], "r": 1}],
        "vertices": {"A": [1, 0], "B": [0, 1], "C": [-1, 0]},
        "edges": [["A", "B"], ["B", "C", True]],
    })
    assert "<circle" in pc and 'stroke-dasharray="4,3"' in pc

    s3 = render_generic_spec_svg({
        "kind": "solid_3d",
        "vertices": {"O": [0, 0, 0], "A": [2, 0, 0], "B": [0, 2, 0], "S": [0, 0, 3]},
        "edges": [["O", "A"], ["O", "B", True], ["S", "A"], ["S", "B"]],
    })
    assert "<line" in s3 and ">S<" in s3


def test_exam_pdf_supports_svg_spec_and_uniform_katex():
    html = build_exam_html(
        p3_items=[
            ExamRenderItem(
                number=1,
                stem=r"Một khối cầu cao $100\text{ cm}$ giá $40.000$ đồng.",
                item_type="short_answer",
                answer="12",
                solution=["Kết quả bằng 12."],
                svg_spec={
                    "kind": "polygon_circle",
                    "circles": [{"center": [0, 0], "r": 1}],
                    "vertices": {"P": [1, 0], "Q": [-1, 0]},
                    "edges": [["P", "Q"]],
                },
            )
        ]
    )
    assert "font-size: 1.0em !important" in html
    assert "100 cm" in html and "40.000" in html
    assert "<circle" in html and "fig-center" in html
    assert "$$$" not in html


def test_shortcut_breaker_with_mock_generator():
    gen = MagicMock()
    gen.generate_text.side_effect = [
        '```json\n{"shortcut": "Dùng thẳng Lucas L_12", "why_too_easy": "Áp công thức"}\n```',
        '```json\n' + json.dumps({
            "break_strategy": "Bắt đúng 1 trong 2 đỉnh đối diện 1 và 7 được chọn",
            "core_insight": "Phân hoạch đối xứng Fibonacci",
            "sympy_code": (
                "naive_ans = 322\n"
                "true_ans = 322 - 13*13 - 5*5\n"
                "assert true_ans != naive_ans\n"
                "print('STEP: N00 =', 169)\n"
                "print('NAIVE_ANSWER:', naive_ans)\n"
                "print('VERIFIED_ANSWER:', true_ans)\n"
            ),
            "stem": "Cho 12 quả cầu xếp vòng tròn, đúng 1 trong 2 quả 1 và 7 được kích hoạt.",
            "answer": "128",
            "compact_solution": ["Bước 1", "Đáp số là 128."],
            "common_mistakes": ["Lấy luôn 322"],
            "visual_intent": "",
        }) + '\n```',
        '```json\n["Áp dụng đối xứng: 322 - 169 - 25 = 128."]\n```',
    ]
    shortcut, _ = attack_shortcut("Đề gốc", ["Lời giải gốc"], generator=gen)
    assert "Lucas" in shortcut
    cand, rep = break_shortcut("Đề gốc", ["Lời giải gốc"], shortcut, generator=gen)
    assert cand is not None
    assert rep.shortcut_broken is True
    assert rep.naive_answer == "322"
    assert rep.true_answer == "128"
    assert cand.answer == "128"
    assert "128" in cand.compact_solution[-1]


def test_box_3d_bottom_first_and_exam_pdf_latex_guards():
    from rag.visual.exam_pdf import select_auto_svg, normalize_exam_latex, _wrap_bare_latex_option
    from rag.visual.geometry_engine import render_box_3d_svg

    svg_std = render_box_3d_svg()
    svg_bot = render_box_3d_svg(bottom_first=True)
    # In bottom_first mode, top-left vertex (y=50) is A' and bottom-left (y=124) is A
    assert 'y="50" font-size="11.5" font-style="italic">A<' in svg_std
    assert 'y="50" font-size="11.5" font-style="italic">A\'<' in svg_bot
    assert 'y="124" font-size="11.5" font-style="italic">A<' in svg_bot

    item = ExamRenderItem(
        number=2,
        stem="Chiếc hộp dạng hình hộp chữ nhật, kiến đi từ đỉnh $A$ ở mặt đáy dưới lên đỉnh $C'$.",
    )
    assert 'y="50" font-size="11.5" font-style="italic">A\'<' in select_auto_svg(item)

    assert r"$\sqrt{9^2 + 12^2} = 15$" in normalize_exam_latex(r"Bằng \sqrt{9^2 + 12^2} = 15 dm.")
    assert _wrap_bare_latex_option(r"S = \int_0^2 |x^2 - 2x|dx") == r"$S = \int_0^2 |x^2 - 2x|dx$"


def test_quality_gate_catches_unrounded_float_and_long_answer():
    from rag.generation.tasks.quiz.quality_gate import _check_solution_hygiene, _check_thpt_4char
    from rag.generation.tasks.quiz.insight_gen import GeneratedCandidate

    cand = GeneratedCandidate(
        slot_id="P2_C04",
        item_type="true_false_4",
        stem="Hàm sinh trưởng",
        answer="ĐĐĐS",
        core_insight="",
        sympy_code="",
        sandbox_stdout="",
        sandbox_stderr="",
        compact_solution=["Tốc độ là 7.73832462503951 cm/tuần."],
        sandbox_ok=True,
    )
    assert "unrounded_float(7.73832462503951)" in _check_solution_hygiene(cand)
    assert _check_thpt_4char("16777216") is False
    assert _check_thpt_4char("2.24") is True
    assert _check_thpt_4char("2025") is True


def test_tf_solution_consistency_pyramid_svg_and_p2_bank_expansion():
    import json
    from pathlib import Path
    from rag.generation.tasks.quiz.quality_gate import _check_solution_hygiene
    from rag.generation.tasks.quiz.insight_gen import GeneratedCandidate
    from rag.visual.exam_pdf import ExamRenderItem, select_auto_svg

    # 1. TF solution–answer contradiction caught
    bad_tf = GeneratedCandidate(
        slot_id="P2_C02",
        item_type="true_false_4",
        stem="Hàm phân thức",
        answer="ĐSĐĐ",
        core_insight="",
        sympy_code="",
        sandbox_stdout="",
        sandbox_stderr="",
        compact_solution=["Giao điểm là I(1; 1). Khẳng định b đúng."],
        sandbox_ok=True,
    )
    assert "tf_solution_answer_mismatch(b:" in _check_solution_hygiene(bad_tf)

    # 2. English debug labels caught
    bad_dbg = GeneratedCandidate(
        slot_id="P3_C05",
        item_type="short_answer",
        stem="Chọn ghế",
        answer="126",
        core_insight="",
        sympy_code="",
        sandbox_stdout="",
        sandbox_stderr="",
        compact_solution=["total subsets: 8568", "valid subsets count: 126"],
        sandbox_ok=True,
    )
    assert "total subsets:" in _check_solution_hygiene(bad_dbg).lower()

    # 3. Regular pyramid S.ABCD routes to SVG with center O and altitude SO
    pyr_svg = select_auto_svg(ExamRenderItem(number=2, stem="Cho khối chóp đều $S.ABCD$ có đáy $ABCD$ là hình vuông."))
    assert ">O<" in pyr_svg and ">D<" in pyr_svg and "<circle" in pyr_svg

    # 4. P2 pattern bank expanded from 9 -> 18 distinct patterns
    bank_path = Path(r"C:\Users\phone\SE2026_T09_preview\services\rag\generation\tasks\quiz\exam_patterns.json")
    pats = json.loads(bank_path.read_text(encoding="utf-8"))["patterns"]
    tf_pats = [p for p in pats if p.get("item_type") == "true_false_4"]
    assert len(tf_pats) >= 18


def test_gdpt2018_scope_guard_in_audit_and_hygiene():
    from rag.generation.tasks.quiz.quality_gate import PairwiseJudgeResult, _check_solution_hygiene
    from rag.generation.tasks.quiz.insight_gen import GeneratedCandidate

    # 1. Problem Audit fails when within_gdpt2018 is False
    jr_bad = PairwiseJudgeResult(
        verdict="at_least_anchor",
        anchor_id="de01_p3_c5",
        conceptual_leap="Markov",
        reason="Ngoài chương trình",
        data_complete=True,
        model_well_posed=True,
        hand_solvable=True,
        within_gdpt2018=False,
    )
    assert jr_bad.audit_ok is False

    # 2. Solution hygiene blocks university tool names in student-facing solution
    cand_uni = GeneratedCandidate(
        slot_id="P3_C04",
        item_type="short_answer",
        stem="Tính diện tích miền phẳng.",
        answer="26.51",
        core_insight="",
        sympy_code="",
        sandbox_stdout="",
        sandbox_stderr="",
        compact_solution=["Tính định thức Jacobian để đổi biến tích phân kép."],
        sandbox_ok=True,
    )
    assert "jacobian" in _check_solution_hygiene(cand_uni).lower()


def test_normalize_curriculum_style_with_mock_generator():
    from rag.generation.tasks.quiz.insight_gen import normalize_curriculum_style

    gen = MagicMock()
    gen.generate_text.return_value = (
        '```json\n'
        + json.dumps({
            "stem": "Cho hình lập phương gồm 8 đỉnh và 6 mặt, mỗi đỉnh gán 1 hoặc 2...",
            "core_insight": "Phân loại theo tổng mỗi mặt K.",
            "compact_solution": ["Bước 1: Xét K trong {4,5,6,7,8}.", "Bước 2: Tổng là 18."],
        })
        + '\n```'
    )
    st, ins, sol = normalize_curriculum_style(
        "Cho bát diện đều đối ngẫu với lập phương...",
        "Đối ngẫu hình học.",
        ["Tổng = 18."],
        "18",
        generator=gen,
    )
    assert "hình lập phương" in st
    assert "bát diện" not in st
    assert len(sol) == 2 and "18" in sol[-1]


def test_neq_restore_vn_comma_match_and_repair_from_audit():
    from rag.generation.tasks.quiz.quality_gate import _check_solution_hygiene
    from rag.generation.tasks.quiz.insight_gen import GeneratedCandidate, _sanitize_math_text, repair_from_audit
    from rag.visual.exam_pdf import normalize_exam_latex

    # 1. \neq corrupted by JSON decoding (\n + eq) restored in both modules
    assert r"\neq" in _sanitize_math_text("5 \neq 3")
    assert r"\neq" in normalize_exam_latex("5 \neq 3")

    # 2. LaTeX Vietnamese decimal comma 0{,}32 matches verified answer 0.32
    cand_ok = GeneratedCandidate(
        slot_id="P3_C05",
        item_type="short_answer",
        stem="Xác suất",
        answer="0.32",
        core_insight="",
        sympy_code="",
        sandbox_stdout="",
        sandbox_stderr="",
        compact_solution=["Bước cuối thu được kết quả là $0{,}32$."],
        sandbox_ok=True,
    )
    assert _check_solution_hygiene(cand_ok) == ""

    # 3. repair_from_audit updates stem/solution while preserving answer
    gen = MagicMock()
    gen.generate_text.return_value = (
        '```json\n'
        + json.dumps({
            "stem": "Cho các số thực dương x, y, z thỏa mãn điều kiện...",
            "core_insight": "Dùng AM-GM và khảo sát hàm 1 biến.",
            "compact_solution": ["Bước 1: Đặt S = x + y + z.", "Bước 2: Giá trị lớn nhất là 1.50."],
        })
        + '\n```'
    )
    repaired = repair_from_audit(
        GeneratedCandidate(
            slot_id="P3_C06",
            item_type="short_answer",
            stem="Đề cũ có câu thừa ít nhất 100 phần tử nguyên.",
            answer="1.50",
            core_insight="",
            sympy_code="",
            sandbox_stdout="",
            sandbox_stderr="",
            compact_solution=["Kết quả 1.50."],
            sandbox_ok=True,
        ),
        ["problem_audit_failed: câu thừa 100 phần tử nguyên"],
        generator=gen,
    )
    assert repaired.answer == "1.50"
    assert "100 phần tử" not in repaired.stem


def test_open_frame_sign_table_and_polish_stdout_grounding():
    from rag.generation.tasks.quiz.insight_gen import normalize_curriculum_style

    html = build_exam_html(
        p1_items=[
            ExamRenderItem(
                number=4,
                stem="Cho bảng xét dấu:\n| $x$ | $-\\infty$ | $-1$ | $2$ | $+\\infty$ |\n|---|---|---|---|---|\n| $f'(x)$ | $+$ | $0$ | $-$ | $0$ | $+$ |",
                item_type="single_choice",
                options=[("A", "a"), ("B", "b"), ("C", "c"), ("D", "d")],
                answer="B",
            )
        ]
    )
    assert 'class="bxd-tbl"' in html
    assert "border: none" in html

    captured: list[str] = []
    gen = MagicMock()

    def _fake_gen(msgs, **_kw):
        captured.append(msgs[1]["content"])
        return '```json\n{"stem":"S","core_insight":"I","compact_solution":["Bước 1: 0,164."]}\n```'

    gen.generate_text.side_effect = _fake_gen
    normalize_curriculum_style("S", "I", ["B"], "ĐĐSS", generator=gen, sandbox_stdout="STEP: p(2.94) = 0.164")
    assert "SỐ LIỆU ĐÃ KIỂM CHỨNG BẰNG PYTHON" in captured[0]
    assert "p(2.94) = 0.164" in captured[0]


def test_insight_runner_converts_candidate_and_renders_exam_html():
    import sys

    ai_root = r"C:\Users\phone\SE2026_T09_preview\services\ai"
    if ai_root not in sys.path:
        sys.path.insert(0, ai_root)

    from app.modules.quiz.insight_runner import (
        _candidate_to_draft,
        render_exam_html_from_drafts,
    )
    from rag.generation.tasks.quiz.architect import ExamSlotPlan
    from rag.generation.tasks.quiz.insight_gen import GeneratedCandidate

    slot = ExamSlotPlan(
        slot_id="p3-c1",
        section_key="part3",
        item_type="short_answer",
        role="bridge",
        level="van_dung",
        primary_topic="hình chóp đều S.ABCD",
    )
    cand = GeneratedCandidate(
        slot_id="p3-c1",
        item_type="short_answer",
        stem="Cho hình chóp đều $S.ABCD$ có cạnh đáy $a$ và đường cao $SO = 3a$. Tính thể tích.",
        answer="1",
        core_insight="Chân đường cao trùng tâm O",
        sympy_code="print('ANSWER: 1')",
        sandbox_ok=True,
        sandbox_stdout="ANSWER: 1",
        sandbox_stderr="",
        compact_solution=["Bước 1: $V = \\frac{1}{3} a^2 \\cdot 3a = a^3$."],
    )
    draft = _candidate_to_draft(slot, cand, passed=True, reasons=[], row_index=0)
    assert draft["status"] == "PASSED"
    assert draft["slot_meta"]["pipeline"] == "insight_v1"
    assert "<svg" in draft["item"]["svg"]

    html = render_exam_html_from_drafts([draft], title="ĐỀ TEST")
    assert "ĐỀ TEST" in html
    assert "<svg" in html
    assert "S.ABCD" in html


def test_normalize_candidate_style_syncs_statements_and_preserves_truth():
    from rag.generation.tasks.quiz.insight_gen import (
        GeneratedCandidate,
        normalize_candidate_style,
    )

    cand = GeneratedCandidate(
        slot_id="p2-c1",
        item_type="true_false_4",
        stem="Xét hàm số $p(t)$ với $t > 0$.",
        answer="ĐĐSĐ",
        core_insight="So sánh đạo hàm",
        sympy_code="print('ĐĐSĐ')",
        sandbox_ok=True,
        sandbox_stdout="ĐĐSĐ",
        sandbox_stderr="",
        statements=[
            {"label": "a", "text": "Ý a cũ", "truth": True},
            {"label": "b", "text": "Ý b cũ", "truth": True},
            {"label": "c", "text": "Ý c cũ", "truth": False},
            {"label": "d", "text": "Ý d cũ", "truth": True},
        ],
        compact_solution=["Bước 1: ĐĐSĐ."],
    )
    gen = MagicMock()
    gen.generate_text.return_value = (
        '```json\n'
        '{"stem":"Xét hàm số $p(t)$ trên $(0; +\\infty)$.","core_insight":"Xét dấu đạo hàm",'
        '"compact_solution":["Bước 1: p(t) tăng."],'
        '"statements":['
        '{"label":"a","text":"Ý a mới","truth":false},'
        '{"label":"b","text":"Ý b mới","truth":true},'
        '{"label":"c","text":"Ý c mới","truth":true},'
        '{"label":"d","text":"Ý d mới","truth":true}'
        ']}\n```'
    )
    out = normalize_candidate_style(cand, generator=gen, sandbox_stdout="p'(t) > 0")
    assert [s["text"] for s in out.statements] == ["Ý a mới", "Ý b mới", "Ý c mới", "Ý d mới"]
    # Ground-truth booleans from Python sandbox must NEVER be overwritten by the editor LLM.
    assert [s["truth"] for s in out.statements] == [True, True, False, True]








