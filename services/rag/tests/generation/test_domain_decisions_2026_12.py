import pytest

from rag.generation.contracts.errors import ContractError
from rag.generation.pipeline import GroundedTaskPipeline
from rag.generation.policy.config import TutorConfig
from rag.generation.tasks.qa.quick import answer_quick
from rag.generation.tasks.qa.render import GENERAL_LABEL, render_answer
from rag.generation.tasks.qa.step import (
    StepSession,
    check_step,
    check_step_v2,
    is_meaningful_attempt,
)
from rag.generation.tasks.quiz import review


def _v1_session(reveal_after: int = 3, allow_reveal: bool = True) -> StepSession:
    return StepSession(
        plan={
            "version": "qa-step-plan-1",
            "status": "planned",
            "problem": "Giải phương trình 2x - 4 = 0",
            "final_answer": "x = 2",
            "steps": [
                {
                    "goal": "Chuyển vế -4 sang phải",
                    "hint": "Cộng 4 vào hai vế.",
                    "hint_more": "2x = 4",
                    "expected": "2x = 4",
                    "evidence": [],
                },
                {
                    "goal": "Chia hai vế cho 2",
                    "hint": "Chia 4 cho 2.",
                    "hint_more": "x = 2",
                    "expected": "2",
                    "computation": "4 / 2",
                    "evidence": [],
                },
            ],
        },
        config=TutorConfig(
            allow_general_knowledge=True,
            hint_reveal_after=reveal_after,
            allow_solution_reveal=allow_reveal,
        ).to_dict(),
    )


def _v2_session(reveal_after: int = 3, allow_reveal: bool = True) -> StepSession:
    return StepSession(
        plan={
            "version": "qa-step-plan-2.vi1",
            "status": "planned",
            "problem": "Giải phương trình x + 3 = 5",
            "final_answer": "x = 2",
            "steps": [
                {
                    "goal": "Tìm x",
                    "expected": "2",
                    "computation": "5 - 3",
                    "verified": True,
                    "value": 2.0,
                    "tolerance": 1e-6,
                    "evidence": [],
                }
            ],
        },
        config=TutorConfig(
            allow_general_knowledge=True,
            hint_reveal_after=reveal_after,
            allow_solution_reveal=allow_reveal,
        ).to_dict(),
    )


@pytest.mark.unit
def test_gd06_is_meaningful_attempt_filters_skips_and_nonsense():
    for rejected in (
        "",
        "   ",
        "?",
        "...",
        "---",
        "skip",
        "Bỏ qua",
        "em không biết",
        "ko biet",
        "chịu thua",
        "xem lời giải",
        "cho em đáp án đi",
        "aaaa",
        "qwerty",
    ):
        assert is_meaningful_attempt(rejected) is False, rejected

    for accepted in ("0", "x = 2", "2x = 4", "v = s / t", "15 km/h", "A", "111"):
        assert is_meaningful_attempt(accepted) is True, accepted


@pytest.mark.unit
def test_gd06_reveal_requires_valid_attempts_and_skips_do_not_count(fake_generator):
    def responder(task, payload, schema, call):
        if task == "qa.step_turn" and payload.get("op") == "hint":
            return {"verdict": "hint", "reply": f"Hãy chuyển vế bước {payload['hint_level']}."}
        if task == "qa.step_turn":
            return {"verdict": "incorrect", "reply": f"Chưa chính xác với {payload.get('student_answer')}."}
        if task == "qa.step_check":
            return {"verdict": "incorrect", "feedback": "Chưa chính xác."}
        raise AssertionError(f"unexpected task {task}")

    pipe = GroundedTaskPipeline(fake_generator(responder))
    session = _v2_session(reveal_after=3, allow_reveal=True)
    assert session.public_view()["can_reveal_solution"] is False
    assert session.public_view()["attempts_until_reveal"] == 3

    # Nonsense/skip inputs are rejected locally without counting toward reveal unlock.
    for noise in ("skip", "không biết", "???", "xem lời giải"):
        ev = check_step_v2(pipe, session, noise)
        assert ev["kind"] == "step_invalid_attempt"
    assert session.valid_attempts == 0
    assert session.wrong_attempts == 0
    with pytest.raises(PermissionError, match="reveal_requires_attempts"):
        session.reveal_solution()

    # Deterministic wrong answers count as valid attempts (3 attempts >= hint_reveal_after=3).
    assert check_step_v2(pipe, session, "9")["kind"] == "step_incorrect"
    assert session.valid_attempts == 1
    assert session.public_view()["attempts_until_reveal"] == 2
    assert check_step_v2(pipe, session, "8")["kind"] == "step_incorrect"
    assert session.valid_attempts == 2
    with pytest.raises(PermissionError, match="reveal_requires_attempts"):
        session.reveal_solution()

    # Keep reveal_after high enough so step doesn't auto-reveal before manual reveal_solution().
    session2 = _v2_session(reveal_after=2, allow_reveal=True)
    # 1 partial check + 1 wrong attempt = 2 valid attempts, still below step auto-reveal threshold (2 wrong).
    calls = 0

    def partial_responder(task, payload, schema, call):
        nonlocal calls
        if task == "qa.step_turn" and payload.get("op") == "check":
            calls += 1
            if calls == 1:
                return {"verdict": "partially_correct", "reply": "Em đã xác định đúng bước tách ẩn, hãy tính tiếp."}
            return {"verdict": "partially_correct", "reply": "Phép biến đổi đi đúng hướng rồi, chỉ cần rút gọn biểu thức nữa thôi."}
        return {"verdict": "hint", "reply": "Gợi ý bước 1."}

    pipe_partial = GroundedTaskPipeline(fake_generator(partial_responder))
    assert check_step_v2(pipe_partial, session2, "em đặt ẩn sang một vế")["kind"] == "step_partially_correct"
    assert check_step_v2(pipe_partial, session2, "em giữ nguyên ẩn ở vế trái")["kind"] == "step_partially_correct"
    view = session2.public_view()
    assert view["valid_attempts"] == 2
    assert view["attempts_until_reveal"] == 0
    assert view["can_reveal_solution"] is True
    revealed = session2.reveal_solution()
    assert revealed["kind"] == "solution"
    assert revealed["final_answer"] == "x = 2"

    # V1 check_step also blocks nonsense without counting and checks attempt gate.
    v1 = _v1_session(reveal_after=2, allow_reveal=True)
    assert check_step(pipe, v1, "bỏ qua")["kind"] == "step_invalid_attempt"
    assert v1.valid_attempts == 0
    assert v1.next_hint()["level"] == 1
    assert v1.next_hint()["level"] == 2
    assert "thêm 2 lượt" in v1.next_hint()["text"]


@pytest.mark.unit
@pytest.mark.parametrize("use_sentence_ids", [False, True])
def test_gd02_quick_qa_general_knowledge_standalone_with_zero_evidence(fake_generator, use_sentence_ids):
    # Disabled -> refuses immediately without calling the model.
    off_ans = answer_quick(
        GroundedTaskPipeline(fake_generator(lambda *a: (_ for _ in ()).throw(AssertionError("called")))),
        question="Định luật Ohm là gì?",
        evidence=[],
        config=TutorConfig(allow_general_knowledge=False),
        use_sentence_ids=use_sentence_ids,
    )
    assert off_ans["status"] == "insufficient_evidence"
    assert off_ans["refusal_reason"] == "no_evidence"

    # Enabled -> allows standalone answered response labeled with general-knowledge notice and zero citations.
    def gen_responder(task, payload, schema, call):
        return {
            "status": "answered",
            "missing_parts": [],
            "claims": [
                {
                    "text": "Định luật Ohm cho biết cường độ dòng điện tỉ lệ thuận với hiệu điện thế và tỉ lệ nghịch với điện trở.",
                    "basis": "general",
                }
            ],
        }

    on_ans = answer_quick(
        GroundedTaskPipeline(fake_generator(gen_responder)),
        question="Định luật Ohm là gì?",
        evidence=[],
        config=TutorConfig(allow_general_knowledge=True),
        use_sentence_ids=use_sentence_ids,
    )
    assert on_ans["status"] == "answered"
    assert len(on_ans["claims"]) == 1
    assert on_ans["claims"][0]["basis"] == "general"
    assert on_ans["claims"][0]["evidence"] == []
    rendered = render_answer(on_ans, lambda *_: {})
    assert rendered["claims"][0]["label"] == GENERAL_LABEL
    assert GENERAL_LABEL == "Kiến thức phổ thông chung (ngoài tài liệu lớp)"


@pytest.mark.unit
def test_short_essay_validate_edit_handles_model_answer_and_forbids_answer_keys():
    original = {
        "type": "short_essay",
        "stem": "Giải thích hiện tượng khúc xạ ánh sáng.",
        "rubric": "Nêu đúng hiện tượng đổi hướng khi truyền xiên góc qua mặt phân cách.",
        "model_answer": "Khúc xạ ánh sáng là hiện tượng tia sáng bị gãy khúc khi truyền xiên góc qua mặt phân cách giữa hai môi trường trong suốt khác nhau.",
        "evidence": [{"source_id": "s1", "source_spans": [], "quote": "Khúc xạ ánh sáng"}],
    }
    updated = review.validate_edit(
        original,
        {
            "type": "short_essay",
            "stem": original["stem"],
            "rubric": original["rubric"],
            "model_answer": "Khi truyền xiên góc giữa hai môi trường trong suốt, tia sáng đổi phương tại mặt phân cách.",
        },
    )
    assert updated["model_answer"].startswith("Khi truyền xiên góc")

    preserved = review.validate_edit(
        original,
        {"type": "short_essay", "stem": original["stem"], "rubric": original["rubric"]},
    )
    assert preserved["model_answer"] == original["model_answer"]

    with pytest.raises(ContractError, match="edit_invalid_text"):
        review.validate_edit(
            original,
            {**original, "model_answer": r"Công thức không hợp lệ $\color{red}{n_1 \sin i}$."},
        )
    with pytest.raises(ContractError, match="essay_answer_key_forbidden"):
        review.validate_edit(original, {**original, "answer": "abc"})
