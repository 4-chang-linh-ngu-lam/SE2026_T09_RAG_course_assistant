"""P0 RAG unit tests: grade pronouns, qa.recap registry, 3-axis qa.plan, directive prompts & LaTeX normalization."""
from __future__ import annotations

from rag.generation.policy.config import (
    TutorConfig,
    tutor_pronouns,
    tutor_style_instruction,
)
from rag.generation.registry import catalog, get
from rag.generation.tasks.qa.condense import DIRECTIVES, PLAN, PLAN_INTENTS, route
from rag.generation.tasks.qa.quick import build_messages_v2
from rag.generation.tasks.qa.recap import RECAP
from rag.generation.tasks.qa.render import normalize_tutor_latex, render_answer


def test_grade_band_pronouns_and_recap_registry():
    for g in (6, 7, 8, 9):
        assert tutor_pronouns(g) == ("Lumi", "em")
        assert "Lumi – em" in tutor_style_instruction(g)
    for g in (10, 11, 12, None):
        assert tutor_pronouns(g) == ("mình", "bạn")
        assert "mình – bạn" in tutor_style_instruction(g)

    assert get("qa.recap") is RECAP
    assert ("qa.recap", "qa-recap-1") in {(item["name"], item["version"]) for item in catalog()}


def test_plan_3_axis_validation_and_c4_route():
    assert "SOCIAL" in PLAN_INTENTS and "RECAP" in PLAN_INTENTS
    assert DIRECTIVES == ("default", "simplify", "example_from_doc", "check_question", "guidance_only")

    assert route("QUICK_QA", "EXERCISE_HELP") == "QUICK_QA"
    assert route("STEP_BY_STEP", "EXERCISE_HELP") == "STEP_BY_STEP"
    assert route("QUICK_QA", "SOCIAL") == "SOCIAL"
    assert route("QUICK_QA", "RECAP") == "RECAP"

    social_val = PLAN.validate(
        {
            "standalone_question": "Cảm ơn Lumi nhé",
            "intent": "SOCIAL",
            "needs_retrieval": True,
            "sub_queries": ["Cảm ơn"],
            "needs_bridge": True,
            "directive": "simplify",
        },
        {"question": "Cảm ơn Lumi nhé"},
        [],
    )
    assert social_val["needs_retrieval"] is False
    assert social_val["sub_queries"] == []
    assert social_val["needs_bridge"] is False
    assert social_val["directive"] == "default"

    recap_val = PLAN.validate(
        {
            "standalone_question": "Tổng hợp nội dung vừa trao đổi",
            "intent": "RECAP",
            "needs_retrieval": True,
            "sub_queries": ["nội dung vừa trao đổi"],
            "needs_bridge": False,
        },
        {"question": "Vừa rồi mình học gì nhỉ"},
        [],
    )
    assert recap_val["needs_retrieval"] is False
    assert recap_val["directive"] == "default"

    ex_val = PLAN.validate(
        {
            "standalone_question": "Giải phương trình y' = y",
            "intent": "EXERCISE_HELP",
            "needs_retrieval": True,
            "sub_queries": [],
            "needs_bridge": False,
        },
        {"question": "Giải y' = y"},
        [],
    )
    assert ex_val["directive"] == "guidance_only"

    sim_val = PLAN.validate(
        {
            "standalone_question": "Giải thích quá trình làm nguội Newton đơn giản hơn",
            "intent": "DOC_QUESTION",
            "needs_retrieval": True,
            "sub_queries": [],
            "needs_bridge": False,
            "directive": "simplify",
        },
        {"question": "Khó hiểu quá, nói đơn giản hơn đi"},
        [],
    )
    assert sim_val["directive"] == "simplify"


def test_quick_directive_prompts_respect_c1_example_policy():
    text = "Hàm số bậc nhất có dạng y = ax + b với a khác 0 và xác định trên tập số thực R."
    ev = [
        {
            "id": "S1",
            "title": "Toán 10",
            "text": text,
            "record": {
                "source_id": "s1",
                "text": text,
                "source_spans": [
                    {"start": 0, "end": len(text), "source_start": 0, "source_end": len(text), "page": 1}
                ],
            },
        }
    ]
    msg_c1_off = build_messages_v2(
        {
            "question": "Cho ví dụ khác",
            "directive": "example_from_doc",
            "grade": 10,
            "config": TutorConfig(allow_general_knowledge=False).to_dict(),
        },
        ev,
    )[0]["content"]
    assert "Ví dụ trong sách" in msg_c1_off
    assert "không tự nghĩ ra" in msg_c1_off

    msg_c1_on = build_messages_v2(
        {
            "question": "Cho ví dụ khác",
            "directive": "example_from_doc",
            "grade": 10,
            "config": TutorConfig(allow_general_knowledge=True).to_dict(),
        },
        ev,
    )[0]["content"]
    assert 'basis "general"' in msg_c1_on

    msg_simplify = build_messages_v2(
        {
            "question": "Giải thích dễ hiểu hơn",
            "directive": "simplify",
            "grade": 8,
            "config": TutorConfig().to_dict(),
        },
        ev,
    )[0]["content"]
    assert "Giải thích lại đơn giản hơn" in msg_simplify
    assert "Lumi – em" in msg_simplify

    msg_check = build_messages_v2(
        {
            "question": "Hỏi thử mình đi",
            "directive": "check_question",
            "grade": 11,
            "config": TutorConfig().to_dict(),
        },
        ev,
    )[0]["content"]
    assert "bắt buộc có check_question" in msg_check


def test_normalize_tutor_latex_and_render_answer():
    raw = (
        "Từ đó thỏa mãn $$ N'(t) = -kN(t), t \\ge 0 $$.\n"
        "Phương trình $ T' = k(T - T_{const}) $ có hằng số T_{const} và N_{0}.\n"
        "$$ N(t) = N_0 e^{-kt} $$\n"
        "Giữ `T_{const}` và giá $5 hay $giá 5 đồng$ nguyên vẹn."
    )
    norm = normalize_tutor_latex(raw)
    assert "thỏa mãn $N'(t) = -kN(t), t \\ge 0$." in norm
    assert "Phương trình $T' = k(T - T_{const})$ có hằng số $T_{const}$ và $N_{0}$." in norm
    assert "\n$$N(t) = N_0 e^{-kt}$$\n" in norm
    assert "`T_{const}`" in norm
    assert "giá $5 hay $giá 5 đồng$ nguyên vẹn." in norm

    rendered = render_answer(
        {
            "status": "answered",
            "claims": [{"text": "Nhiệt độ $ T_{const} $ và $$ y' = y $$.", "basis": "source", "evidence": []}],
            "missing_parts": [],
        },
        lambda *_a: None,
    )
    assert rendered["claims"][0]["text"] == "Nhiệt độ $T_{const}$ và $y' = y$."
