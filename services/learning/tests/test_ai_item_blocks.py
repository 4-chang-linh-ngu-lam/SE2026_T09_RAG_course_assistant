"""AI items may carry an evidence table (``item.blocks``) through import, snapshot and export."""

from types import SimpleNamespace

import pytest

from app.common.errors import AppError
from app.modules.bank.grading_engine import normalize_ai_item_to_bank, strip_answer_keys
from app.modules.bank.service import _snapshot_question_from_bank_item
from app.modules.exam_export.latex_sanitizer import lint_question_latex

TABLE = {
    "kind": "table",
    "caption": "Bảng 2. Dân số Việt Nam (triệu người)",
    "headers": ["Năm", "2000", "2010", "2020"],
    "rows": [["Dân số", "77,6", "87,1", "97,6"]],
}


def _payload(blocks):
    return {
        "idempotency_key": "draft-1",
        "item": {
            "type": "single_choice",
            "stem": "Cho bảng số liệu sau. Dân số năm 2020 tăng bao nhiêu triệu người so với năm 2000?",
            "correct_answer": "$20$",
            "distractors": [{"text": "$9{,}5$"}, {"text": "$10{,}5$"}, {"text": "$30$"}],
            "explanation": "$97{,}6 - 77{,}6 = 20$.",
            "blocks": blocks,
        },
        "sources": [],
    }


def _row(item):
    return SimpleNamespace(
        id="00000000-0000-0000-0000-000000000001",
        type=item["type"],
        prompt=item["prompt"],
        explanation=item["explanation"],
        rubric=item["rubric"],
        body_json=item["body_json"],
        key_json=item["key_json"],
        source_ref_json=item["source_ref_json"],
        default_points=1.0,
        topic="Dân số",
    )


def test_table_block_is_stored_and_reaches_both_question_formats():
    item = normalize_ai_item_to_bank(_payload([TABLE]))
    assert item["body_json"]["blocks"] == [TABLE]

    practice = _snapshot_question_from_bank_item(_row(item), {}, target_kind="PRACTICE")
    assessment = _snapshot_question_from_bank_item(_row(item), {}, target_kind="ASSESSMENT")
    assert practice["blocks"] == [TABLE]
    assert assessment["blocks"] == [TABLE]
    # Students see the table (it is question content, not an answer key).
    assert strip_answer_keys(assessment)["blocks"] == [TABLE]
    # And the exam printer accepts it.
    assert lint_question_latex(assessment) == []


def test_item_without_blocks_keeps_previous_shape():
    item = normalize_ai_item_to_bank(_payload(None))
    assert "blocks" not in item["body_json"]
    assert "blocks" not in _snapshot_question_from_bank_item(_row(item), {}, target_kind="ASSESSMENT")


@pytest.mark.parametrize(
    "blocks",
    [
        [{"kind": "image", "caption": "", "headers": [], "rows": []}],
        [{**TABLE, "rows": [["Dân số", "77,6"]]}],
        [{**TABLE, "headers": []}],
        [{**TABLE, "caption": "x" * 301}],
        "not-a-list",
        [TABLE, TABLE, TABLE, TABLE],
    ],
)
def test_malformed_blocks_are_refused(blocks):
    with pytest.raises(AppError):
        normalize_ai_item_to_bank(_payload(blocks))


def test_imported_questions_have_the_complete_editor_shape():
    from app.modules.assessment.schemas import Question
    from app.modules.assessment.service import editor_question

    item = normalize_ai_item_to_bank(_payload(None))
    snapshot = _snapshot_question_from_bank_item(_row(item), {}, target_kind="ASSESSMENT")
    for field in ("manual_grading_required", "accepted_answers", "tolerance"):
        assert field in snapshot, field
    # Drafts stored before this fix lacked them: reading fills the schema defaults.
    legacy = {k: v for k, v in snapshot.items() if k not in {"manual_grading_required", "accepted_answers", "tolerance"}}
    filled = editor_question(legacy)
    defaults = Question(id="q", type="single_choice", prompt="p", points=1)
    assert filled["manual_grading_required"] is defaults.manual_grading_required
    assert filled["accepted_answers"] == defaults.accepted_answers
    assert filled["tolerance"] == defaults.tolerance
    assert editor_question({**legacy, "type": "short_essay"})["manual_grading_required"] is True
