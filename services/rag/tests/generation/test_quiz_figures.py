"""Quiz items may print a figure of the evidence pages, by reference only (P3)."""

from types import SimpleNamespace

import pytest
from rag.generation.contracts.errors import ContractError
from rag.generation.contracts.evidence import concat_records, evidence_items
from rag.generation.tasks.quiz import items, review
from rag.generation.tasks.quiz.figures import evidence_figures
from rag.generation.tasks.quiz.verify import checks_verifier

TEXT = ("Hình 3 là sơ đồ mạch điện gồm nguồn điện, công tắc và bóng đèn mắc nối tiếp. "
        "Khi đóng công tắc, dòng điện chạy qua bóng đèn và đèn sáng.")
FIG = {"document_id": "11111111-1111-1111-1111-111111111111",
       "document_version_id": "22222222-2222-2222-2222-222222222222",
       "block_id": "p3-b7", "page": 3, "caption": "Hình 3. Sơ đồ mạch điện",
       "description": "Mạch kín: pin, công tắc K, bóng đèn Đ."}


def _record(text=TEXT, figures=(FIG,), rid="r1"):
    rec = {"id": rid, "source_id": "doc-1", "section_path": ["Bài 3"], "text": text,
           "source_spans": [{"start": 0, "end": len(text), "source_start": 0, "source_end": len(text),
                             "block_id": "b1", "section_id": "s1"}]}
    if figures:
        rec["figures"] = [dict(f) for f in figures]
    return rec


def _ctx():
    return SimpleNamespace(evidence=[{"text": TEXT}], task_input={})


@pytest.mark.unit
def test_joined_records_keep_each_page_figure_once():
    other = {**FIG, "block_id": "p4-b1", "page": 4}
    joined = concat_records([_record(), _record(figures=(FIG, other), rid="r2"), _record(figures=(), rid="r3")])
    assert [f["block_id"] for f in joined["figures"]] == ["p3-b7", "p4-b1"]
    assert "figures" not in concat_records([_record(figures=())])
    figs = evidence_figures(evidence_items([joined]))
    assert [f["id"] for f in figs] == ["F1", "F2"]


@pytest.mark.unit
def test_item_may_show_a_listed_figure_as_a_reference_only():
    evidence = evidence_items([_record()])
    task_input = {"type": "single_choice", "level": "hieu", "grade": 9, "subject": "Vật lí", "language": "vi",
                  "facts": [{"statement": "Đóng công tắc thì đèn sáng", "kind": "cause"}]}
    system, user = (m["content"] for m in items.build_messages_v2(task_input, evidence))
    assert "FIGURE OPTION" in system and '"figures"' in user and "Sơ đồ mạch điện" in user
    schema = items.build_schema_v2(task_input, evidence)
    assert schema["properties"]["figure"]["enum"] == ["", "F1"]
    assert "table" not in schema["properties"]

    cite = [next(iter(items.sentence_id_index(evidence)[1]))]
    value = {"stem": "Quan sát hình sau. Khi đóng công tắc K thì điều gì xảy ra?",
             "correct_answer": "Đèn sáng", "distractors": [
                 {"text": "Đèn tắt", "misconception": "a"}, {"text": "Pin hết điện", "misconception": "b"},
                 {"text": "Không có dòng điện", "misconception": "c"}],
             "explanation": "Mạch kín nên có dòng điện qua đèn.", "cite": cite, "figure": "F1"}
    item = items.validate_v2(value, task_input, evidence)
    assert item["blocks"] == [{"kind": "image", "caption": "Hình 3. Sơ đồ mạch điện",
                               "document_id": FIG["document_id"], "document_version_id": FIG["document_version_id"],
                               "block_id": "p3-b7", "page": 3}]
    # "Quan sát hình sau" is a reference to a figure the student sees; without it, it is not.
    assert checks_verifier(item, _ctx()).reject is None
    bare = {k: v for k, v in item.items() if k != "blocks"}
    assert checks_verifier(bare, _ctx()).reject == "non_self_contained"
    with pytest.raises(ContractError, match="unknown_figure"):
        items.validate_v2({**value, "figure": "F7"}, task_input, evidence)


@pytest.mark.unit
def test_teacher_can_keep_or_drop_the_figure_but_not_point_it_elsewhere():
    block = {"kind": "image", "caption": "Hình 3", "document_id": FIG["document_id"],
             "document_version_id": FIG["document_version_id"], "block_id": "p3-b7", "page": 3}
    original = {"type": "short_essay", "stem": "Quan sát hình sau và giải thích vì sao đèn sáng.",
                "rubric": "Nêu mạch kín.", "blocks": [block], "evidence": []}
    assert review.validate_edit(original, {k: v for k, v in original.items() if k != "blocks"})["blocks"] == [block]
    assert "blocks" not in review.validate_edit(original, {**original, "blocks": []})
    forged = {**block, "document_id": "33333333-3333-3333-3333-333333333333"}
    with pytest.raises(ContractError, match="edit_invalid_blocks"):
        review.validate_edit(original, {**original, "blocks": [forged]})
