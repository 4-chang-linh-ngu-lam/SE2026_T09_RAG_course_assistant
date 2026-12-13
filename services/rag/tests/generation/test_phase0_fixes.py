from __future__ import annotations

import json
import pytest

from rag.citations.source_quotes import SourceBoundSchemaError
from rag.generation.contracts.citations import quote_enums, sentence_quote_enums
from rag.generation.contracts.errors import ContractError
from rag.generation.contracts.evidence import evidence_items
from rag.generation.grounding.safe_math import MathError, parse_number
from rag.generation.pipeline import GroundedTaskPipeline, TaskSpec
from rag.generation.runtime.budget import TRIM_DROP_TAIL, TRIM_NONE, TRIM_SENTENCES
from rag.generation.runtime.sampling import GROUNDED_QA
from rag.generation.tasks.qa.step import _rounding_tolerance
from rag.generation.tasks.quiz import review as quiz_review
from rag.generation.tasks.quiz.assemble import assemble
from rag.generation.tasks.quiz.facts import extract_facts
from rag.generation.tasks.quiz.knowledge_units import KnowledgeUnit
from tests.generation.conftest import FakeGenerator, make_record


@pytest.mark.unit
def test_safe_math_parse_number_and_rounding_tolerance():
    assert parse_number("0.125") == pytest.approx(0.125)
    assert parse_number("3.142") == pytest.approx(3.142)
    assert parse_number("1.414") == pytest.approx(1.414)
    assert parse_number("-0.005") == pytest.approx(-0.005)
    assert parse_number("1e+3") == pytest.approx(1000.0)
    assert parse_number("3,5") == pytest.approx(3.5)
    assert parse_number("0,125") == pytest.approx(0.125)
    assert parse_number("1.000.000,5") == pytest.approx(1000000.5)
    assert parse_number("1.000.000") == pytest.approx(1000000.0)
    assert parse_number("1.000,5") == pytest.approx(1000.5)
    assert parse_number("1,000.5") == pytest.approx(1000.5)
    assert parse_number("1,000,000") == pytest.approx(1000000.0)
    assert parse_number("1 000") == pytest.approx(1000.0)

    with pytest.raises(MathError):
        parse_number("0.000.000")

    assert _rounding_tolerance("0.125") == pytest.approx(0.0005)
    assert _rounding_tolerance("3.142") == pytest.approx(0.0005)
    assert _rounding_tolerance("1.000.000,5") == pytest.approx(0.05)
    assert _rounding_tolerance("1.000.000") == pytest.approx(0.0)
    assert _rounding_tolerance("3,5") == pytest.approx(0.05)


@pytest.mark.unit
def test_pipeline_and_budget_handle_source_bound_schema_error_gracefully():
    class CountingFake(FakeGenerator):
        def count_request_tokens(self, messages, _schema):
            return self.count_messages(messages)

    good_ev = evidence_items(
        [
            make_record("Định luật Ôm: I = U / R trong mạch kín.", record_id="ok-1"),
            make_record("⟦Phần tài liệu chưa dùng được: đoạn văn⟧", record_id="bad-1"),
        ]
    )

    def build_messages(_task_input, ev):
        for item in ev:
            if "chưa dùng được" in item["text"]:
                raise SourceBoundSchemaError("unquotable_item")
        return [{"role": "user", "content": json.dumps({"task": "t", "ev": [e["id"] for e in ev]})}]

    def build_schema(_task_input, _ev):
        return {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}

    spec_drop = TaskSpec(
        name="test.drop_unquotable",
        version="1",
        profile=GROUNDED_QA,
        max_new_tokens=64,
        build_messages=build_messages,
        build_schema=build_schema,
        validate=lambda val, _ti, _ev: val,
        trim=TRIM_DROP_TAIL,
        min_evidence=1,
    )
    gen = CountingFake(lambda *_a: {"ok": True})
    res_drop = GroundedTaskPipeline(gen).run(spec_drop, {}, good_ev, seed=1)
    assert res_drop.ok is True
    assert res_drop.dropped_evidence_ids == ("S2",)

    # Single unquotable item with TRIM_NONE must return error_code cleanly instead of crashing.
    spec_none = TaskSpec(
        name="test.fail_unquotable",
        version="1",
        profile=GROUNDED_QA,
        max_new_tokens=64,
        build_messages=build_messages,
        build_schema=build_schema,
        validate=lambda val, _ti, _ev: val,
        trim=TRIM_NONE,
        min_evidence=1,
    )
    res_fail = GroundedTaskPipeline(gen).run(spec_none, {}, good_ev[1:], seed=1)
    assert res_fail.ok is False
    assert res_fail.error_code == "evidence_not_quotable"

    # Post-trim shrink inside count_request_tokens loop also catches SourceBoundSchemaError.
    def shrinking_messages(_task_input, ev):
        if len(ev) == 1 and "Câu hai" not in ev[0]["text"]:
            raise SourceBoundSchemaError("truncated_to_unquotable")
        return [{"role": "user", "content": json.dumps({"task": "t", "text": ev[0]["text"]})}]

    class StrictCountFake(FakeGenerator):
        def count_messages(self, _messages):
            # Initial pack fits cleanly; count_request_tokens is slightly over limit so sentence trim triggers.
            return 200

        def count_request_tokens(self, _messages, _schema):
            return self.context_tokens + 200

    spec_shrink = TaskSpec(
        name="test.shrink_unquotable",
        version="1",
        profile=GROUNDED_QA,
        max_new_tokens=64,
        build_messages=shrinking_messages,
        build_schema=build_schema,
        validate=lambda val, _ti, _ev: val,
        trim=TRIM_SENTENCES,
        min_evidence=1,
    )
    long_ev = evidence_items(
        [
            make_record(
                "Câu một về phản ứng hóa học cơ bản trong phòng thí nghiệm. "
                "Câu hai về tốc độ phản ứng rất rõ ràng và đầy đủ.",
                record_id="shrink-1",
            )
        ]
    )
    res_shrink = GroundedTaskPipeline(StrictCountFake(lambda *_a: {"ok": True})).run(
        spec_shrink, {}, long_ev, seed=1
    )
    assert res_shrink.ok is False
    assert res_shrink.error_code == "evidence_not_quotable"


@pytest.mark.unit
def test_facts_v2_uses_sentence_quote_enums_on_comma_heavy_units():
    # Construct 30 comma-heavy short sentences (> 256 unique clause snippets for quote_enums, 30 sentence units <= 256).
    sentences = [
        f"Mục {idx}: " + ", ".join(f"d{idx}_{i}" for i in range(1, 13)) + "."
        for idx in range(1, 31)
    ]
    dense_text = " ".join(sentences)

    rec_theory = make_record(dense_text, record_id="ku-dense-th", section_path=("Chương 1", "Bài 1"))
    ev_theory = evidence_items([rec_theory])
    with pytest.raises(SourceBoundSchemaError, match="snippet_budget_exceeded"):
        quote_enums(ev_theory)
    s_enums = sentence_quote_enums(ev_theory)
    assert len(s_enums["S1"]) == 30

    def responder(task, _payload, _schema, _call):
        if task == "quiz.fact_extract":
            return {
                "facts": [
                    {
                        "statement": "Mục 1 xác định các đại lượng trong mạch số 1.",
                        "kind": "definition",
                        "level_hint": "biet",
                        "cite": ["S1.1"],
                    }
                ]
            }
        return {
            "exercises": [
                {
                    "statement": "Mục 1 xác định các đại lượng trong mạch số 1 theo bài tập mẫu.",
                    "method": "",
                    "cite": ["S1.1"],
                }
            ]
        }

    pipeline = GroundedTaskPipeline(FakeGenerator(responder))
    ku_theory = KnowledgeUnit(
        id="ku-t-dense",
        document_version_id="v1",
        source_id="doc-v1",
        section_path=("Chương 1", "Bài 1"),
        text=dense_text,
        record=rec_theory,
        token_count=300,
        exercise=False,
    )
    out_t = extract_facts(pipeline, ku_theory, grade=10, subject="Vật lí", use_sentence_ids=True)
    assert out_t["error_code"] is None
    assert len(out_t["facts"]) == 1
    assert out_t["facts"][0]["quotes"][0]["quote"].startswith("Mục 1:")

    rec_ex = make_record(dense_text, record_id="ku-dense-ex", section_path=("Chương 1", "Bài tập"))
    ku_ex = KnowledgeUnit(
        id="ku-x-dense",
        document_version_id="v1",
        source_id="doc-v1",
        section_path=("Chương 1", "Bài tập"),
        text=dense_text,
        record=rec_ex,
        token_count=300,
        exercise=True,
    )
    out_x = extract_facts(
        pipeline, ku_ex, grade=10, subject="Vật lí", use_sentence_ids=True, allow_exercise=True
    )
    assert out_x["error_code"] is None
    assert len(out_x["facts"]) == 1
    assert out_x["facts"][0]["kind"] == "exercise"


@pytest.mark.unit
def test_assemble_copies_item_blocks_when_present():
    table_block = {"kind": "table", "caption": "Bảng số liệu", "headers": ["t", "v"], "rows": [["1", "5"]]}
    with_blocks = {
        "slot_id": "r0-0",
        "item": {
            "type": "single_choice",
            "stem": "Dựa vào bảng, vận tốc tại $t=1$ là bao nhiêu?",
            "correct_answer": "5 m/s",
            "distractors": [
                {"text": "1 m/s", "misconception": "Nhầm thời gian"},
                {"text": "10 m/s", "misconception": "Nhân đôi"},
            ],
            "explanation": "Đọc từ hàng đầu.",
            "blocks": [table_block],
        },
    }
    without_blocks = {
        "slot_id": "r0-1",
        "item": {
            "type": "short_answer",
            "stem": "Công thức tính vận tốc?",
            "answer": {"kind": "text", "value": "v = s/t", "accepted": [], "match_keys": ["v = s/t"]},
            "explanation": "",
        },
    }
    layouts = assemble([with_blocks, without_blocks], seed=7)
    assert layouts[0]["blocks"] == [table_block]
    layouts[0]["blocks"][0]["caption"] = "mutated"
    assert table_block["caption"] == "Bảng số liệu"
    assert "blocks" not in layouts[1]


@pytest.mark.unit
def test_review_validate_edit_recomputes_short_answer_fields():
    orig_num = {
        "type": "short_answer",
        "stem": "Tính $2 + 3$.",
        "answer": {
            "kind": "number",
            "value": "5",
            "value_number": 5.0,
            "unit": "cm",
            "tolerance": 0.01,
            "computation": "2 + 3",
            "computation_verified": True,
        },
        "explanation": "Cộng hai số.",
        "evidence": [{"source_id": "doc-1", "quote": "q", "source_spans": []}],
    }
    # Editing answer value to "6" recomputes value_number=6.0 and drops stale "2 + 3" computation.
    edited_num = quiz_review.validate_edit(
        orig_num,
        {
            **orig_num,
            "stem": "Tính $2 + 4$.",
            "answer": {**orig_num["answer"], "value": "6", "value_number": 5.0},
        },
    )
    assert edited_num["answer"]["value_number"] == 6.0
    assert edited_num["answer"]["computation"] == ""
    assert edited_num["answer"]["computation_verified"] is False

    # Updating computation to match updated value re-verifies computation.
    reverified = quiz_review.validate_edit(
        orig_num,
        {
            **orig_num,
            "stem": "Tính $2 + 4$.",
            "answer": {"kind": "number", "value": "6", "computation": "2 + 4"},
        },
    )
    assert reverified["answer"]["value_number"] == 6.0
    assert reverified["answer"]["computation_verified"] is True
    assert reverified["answer"]["unit"] == "cm"

    with pytest.raises(ContractError, match="edit_invalid_answer"):
        quiz_review.validate_edit(
            orig_num,
            {**orig_num, "answer": {"kind": "number", "value": "không phải số"}},
        )
    with pytest.raises(ContractError, match="edit_invalid_answer"):
        quiz_review.validate_edit(
            orig_num,
            {**orig_num, "answer": {"kind": "number", "value": "10", "tolerance": 5.0}},
        )

    orig_text = {
        "type": "short_answer",
        "stem": "Khí nào duy trì sự cháy?",
        "answer": {
            "kind": "text",
            "value": "Oxi",
            "accepted": ["O2"],
            "match_keys": ["oxi", "o2"],
        },
        "explanation": "Oxi duy trì sự cháy.",
        "evidence": [{"source_id": "doc-1", "quote": "q", "source_spans": []}],
    }
    edited_text = quiz_review.validate_edit(
        orig_text,
        {
            **orig_text,
            "answer": {"kind": "text", "value": "Oxygen.", "accepted": ["Khí oxi"]},
        },
    )
    assert edited_text["answer"]["match_keys"] == ["oxygen", "khí oxi"]
    with pytest.raises(ContractError, match="edit_invalid_answer"):
        quiz_review.validate_edit(
            orig_text,
            {**orig_text, "answer": {"kind": "text", "value": "   ", "accepted": []}},
        )
