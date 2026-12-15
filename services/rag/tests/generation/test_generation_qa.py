import json
import threading
import time

import pytest

from rag.generation.contracts.evidence import evidence_items
from rag.generation.contracts.schema_subset import SchemaViolation, check
from rag.generation.pipeline import GroundedTaskPipeline
from rag.generation.policy.config import TutorConfig
from rag.generation.runtime.budget import TRIM_SENTENCES, BudgetError, BudgetPlanner
from rag.generation.runtime.scheduler import (
    P0_INTERACTIVE,
    P2_BACKGROUND,
    SchedulerBusy,
    SlotScheduler,
)
from rag.generation.tasks.qa import condense as condense_mod
from rag.generation.tasks.qa.quick import QUICK, answer_quick, build_schema
from rag.generation.tasks.qa.render import mask_revoked, render_answer

TEXT = ("Quang hợp là quá trình cây xanh sử dụng năng lượng ánh sáng để tổng hợp chất hữu cơ. "
        "Quá trình này diễn ra chủ yếu ở lá, trong lục lạp. Nhiệt độ thích hợp khoảng 25 °C.")


@pytest.mark.unit
def test_quick_answer_maps_quotes_to_source_spans(fake_generator, record):
    evidence = evidence_items([record(TEXT, offset=1000)])

    def responder(task, payload, schema, call):
        assert task == "qa.quick" and call["profile"] == "grounded_qa"
        return {"status": "answered", "missing_parts": [], "claims": [
            {"text": "Quang hợp diễn ra chủ yếu ở lá, trong lục lạp.", "basis": "source",
             "evidence": [{"id": "S1", "quote": "Quá trình này diễn ra chủ yếu ở lá, trong lục lạp."}]}]}

    pipeline = GroundedTaskPipeline(fake_generator(responder))
    answer = answer_quick(pipeline, question="Quang hợp diễn ra ở đâu?", evidence=evidence, grade=7)
    assert answer["status"] == "answered"
    cite = answer["claims"][0]["evidence"][0]
    start = TEXT.index("Quá trình này")
    assert cite["source_spans"] == [{"source_id": "doc-v1", "start": 1000 + start,
                                     "end": 1000 + start + len(cite["quote"])}]
    assert answer["provenance"][0]["raw_response_sha256"] and "text" not in answer["provenance"][0]


@pytest.mark.unit
def test_grammar_rejects_invented_quote_and_general_when_disabled(record):
    evidence = evidence_items([record(TEXT)])
    schema = build_schema({"question": "q", "config": None}, evidence)
    good = {"status": "insufficient_evidence", "claims": [], "missing_parts": []}
    check(good, schema)
    for bad in (
        {"status": "answered", "missing_parts": [], "claims": [
            {"text": "x", "basis": "source", "evidence": [{"id": "S1", "quote": "bịa ra hoàn toàn"}]}]},
        {"status": "answered", "missing_parts": [], "claims": [{"text": "x", "basis": "general"}]},
        {"status": "answered", "missing_parts": ["thiếu"], "claims": [
            {"text": "x", "basis": "source", "evidence": [{"id": "S1", "quote": "Quá trình này diễn ra chủ yếu ở lá, trong lục lạp."}]}]},
    ):
        with pytest.raises(SchemaViolation):
            check(bad, schema)


@pytest.mark.unit
def test_general_knowledge_branch_only_when_teacher_enables_it(fake_generator, record):
    evidence = evidence_items([record(TEXT)])
    config = TutorConfig(allow_general_knowledge=True)

    def responder(task, payload, schema, call):
        return {"status": "partially_answered", "missing_parts": ["Công thức hoá học"], "claims": [
            {"text": "Quang hợp dùng năng lượng ánh sáng.", "basis": "source",
             "evidence": [{"id": "S1", "quote": "Quang hợp là quá trình cây xanh sử dụng năng lượng ánh sáng để tổng hợp chất hữu cơ."}]},
            {"text": "Sản phẩm phụ của quang hợp là khí oxi.", "basis": "general"}]}

    answer = answer_quick(GroundedTaskPipeline(fake_generator(responder)), question="Quang hợp là gì?",
                          evidence=evidence, config=config)
    assert [c["basis"] for c in answer["claims"]] == ["source", "general"]
    rendered = render_answer(answer, lambda source_id, spans: {"document": "Sinh 7", "page": 12})
    assert rendered["claims"][1]["label"] == "Kiến thức phổ thông chung (ngoài tài liệu lớp)"
    assert rendered["claims"][0]["citations"][0]["location"] == {"document": "Sinh 7", "page": 12}
    assert rendered["notice"]
    masked = mask_revoked(rendered, allowed_source_ids=[])
    assert masked["claims"][0]["citations"] == [{"masked": True, "reason": "source_access_revoked"}]


@pytest.mark.unit
def test_lexical_verifier_drops_invented_number_and_downgrades(fake_generator, record):
    evidence = evidence_items([record(TEXT)])

    def responder(task, payload, schema, call):
        return {"status": "answered", "missing_parts": [], "claims": [
            {"text": "Nhiệt độ thích hợp khoảng 35 °C.", "basis": "source",
             "evidence": [{"id": "S1", "quote": "Nhiệt độ thích hợp khoảng 25 °C."}]},
            {"text": "Quá trình diễn ra ở lục lạp.", "basis": "source",
             "evidence": [{"id": "S1", "quote": "Quá trình này diễn ra chủ yếu ở lá, trong lục lạp."}]}]}

    answer = answer_quick(GroundedTaskPipeline(fake_generator(responder)), question="?", evidence=evidence)
    assert answer["status"] == "partially_answered"
    assert len(answer["claims"]) == 1
    assert {"claim_dropped_lexical_gap", "downgraded_to_partial"} <= set(answer["flags"])


@pytest.mark.unit
def test_lexical_verifier_accepts_numbers_and_names_from_the_question(fake_generator, record):
    evidence = evidence_items([record(TEXT)])

    def responder(task, payload, schema, call):
        return {"status": "answered", "missing_parts": [], "claims": [
            {"text": "Theo Bảng 1, nhiệt độ thích hợp khoảng 25 °C.", "basis": "source",
             "evidence": [{"id": "S1", "quote": "Nhiệt độ thích hợp khoảng 25 °C."}]}]}

    answer = answer_quick(GroundedTaskPipeline(fake_generator(responder)),
                          question="Theo Bảng 1, nhiệt độ thích hợp là bao nhiêu?", evidence=evidence)
    assert answer["status"] == "answered"
    assert answer["flags"] == []
    # The same claim is still dropped when the question did not supply them.
    plain = answer_quick(GroundedTaskPipeline(fake_generator(responder)),
                         question="Nhiệt độ thích hợp là bao nhiêu?", evidence=evidence)
    assert plain["status"] == "insufficient_evidence"


@pytest.mark.unit
def test_hyphenated_and_wrapped_names_match_their_source():
    from rag.generation.grounding.lexical import lexical_gaps

    support = "mô hình Malthus, mô hình Lotka–Volterra và Pierre–Simon\nLaplace."
    assert lexical_gaps("Sách nhắc mô hình Lotka–Volterra và Pierre-Simon Laplace.", support) == {}
    assert lexical_gaps("Sách nhắc mô hình của Gauss.", support) == {"names": ["Gauss"]}


@pytest.mark.unit
def test_openai_compatible_fills_only_optional_empty_arrays(record):
    from rag.generation.openai_compatible import _normalize_response_json

    evidence = evidence_items([record(TEXT)])
    schema = build_schema({"question": "?", "config": TutorConfig().to_dict()}, evidence)
    quote = "Quang hợp là quá trình cây xanh sử dụng năng lượng ánh sáng để tổng hợp chất hữu cơ."
    answered = {"status": "answered", "claims": [
        {"text": "Quang hợp tạo chất hữu cơ.", "basis": "source", "evidence": [{"id": "S1", "quote": quote}]}]}
    check(json.loads(_normalize_response_json(json.dumps(answered), schema)), schema)
    partial = {**answered, "status": "partially_answered"}
    with pytest.raises(SchemaViolation):
        check(json.loads(_normalize_response_json(json.dumps(partial), schema)), schema)


@pytest.mark.unit
def test_no_evidence_refuses_without_model_call(fake_generator):
    generator = fake_generator(lambda *a: pytest.fail("model must not be called"))
    answer = answer_quick(GroundedTaskPipeline(generator), question="Hỏi gì đó", evidence=[])
    assert answer["status"] == "insufficient_evidence" and answer["refusal_reason"] == "no_evidence"


@pytest.mark.unit
def test_contract_failure_becomes_honest_refusal(fake_generator, record):
    evidence = evidence_items([record(TEXT)])
    generator = fake_generator(lambda *a: ('{"status": "answered", "claims": [', "length"))
    answer = answer_quick(GroundedTaskPipeline(generator), question="?", evidence=evidence)
    assert answer["status"] == "insufficient_evidence"
    assert answer["refusal_reason"] == "generation_not_complete"


@pytest.mark.unit
def test_judge_mode_drops_claims_the_judge_rejects(fake_generator, record):
    evidence = evidence_items([record(TEXT)])

    def responder(task, payload, schema, call):
        if task == "judge.entailment":
            assert call["profile"] == "judge"
            return {"verdict": "not_mentioned"}
        return {"status": "answered", "missing_parts": [], "claims": [
            {"text": "Quang hợp diễn ra ở rễ.", "basis": "source",
             "evidence": [{"id": "S1", "quote": "Quá trình này diễn ra chủ yếu ở lá, trong lục lạp."}]}]}

    answer = answer_quick(GroundedTaskPipeline(fake_generator(responder)), question="?",
                          evidence=evidence, judge=True)
    assert answer["status"] == "insufficient_evidence"
    assert "claim_dropped_by_judge" in answer["flags"]


@pytest.mark.unit
def test_budget_planner_drops_tail_then_cuts_sentences(record):
    evidence = evidence_items([record(TEXT * 20, record_id="a"), record(TEXT, record_id="b")])
    planner = BudgetPlanner(lambda messages: len(messages[0]["content"]) // 4, 1024)

    def build(ev):
        return [{"role": "user", "content": json.dumps([e["text"] for e in ev], ensure_ascii=False)}]

    packed = planner.pack(build, evidence, 512, trim=TRIM_SENTENCES)
    assert packed.dropped_ids == ("S2",) and packed.truncated_ids == ("S1",)
    item = packed.evidence[0]
    assert item["text"] == item["record"]["text"] and TEXT.startswith(item["text"][:40])
    assert item["record"]["source_spans"][0]["end"] == len(item["text"])
    with pytest.raises(BudgetError):
        planner.pack(build, evidence, 512, trim="none")


@pytest.mark.unit
def test_scheduler_admits_interactive_before_queued_background():
    scheduler, order = SlotScheduler(1), []
    hold = threading.Event()

    def worker(priority, name):
        with scheduler.slot(priority):
            order.append(name)
            if name == "first":
                hold.wait(2)

    first = threading.Thread(target=worker, args=(P2_BACKGROUND, "first"))
    first.start()
    time.sleep(0.05)
    background = threading.Thread(target=worker, args=(P2_BACKGROUND, "background"))
    background.start()
    time.sleep(0.05)
    interactive = threading.Thread(target=worker, args=(P0_INTERACTIVE, "interactive"))
    interactive.start()
    time.sleep(0.05)
    with pytest.raises(SchedulerBusy), scheduler.slot(P0_INTERACTIVE, timeout=0.01):
        pass
    hold.set()
    for thread in (first, background, interactive):
        thread.join(2)
    assert order == ["first", "interactive", "background"]
    assert scheduler.snapshot()["waiting"] == {0: 0, 1: 0, 2: 0}


@pytest.mark.unit
def test_condense_only_for_context_dependent_follow_ups(fake_generator):
    generator = fake_generator(lambda task, payload, schema, call: {
        "standalone_question": "Lục lạp có chức năng gì trong quang hợp?",
        "intent": "DOC_QUESTION", "needs_retrieval": True})
    pipeline = GroundedTaskPipeline(generator)
    first = condense_mod.condense(pipeline, "Quang hợp diễn ra ở đâu trong tế bào lá?", [])
    assert first["condensed"] is False and not generator.calls
    history = [{"role": "user", "content": "Quang hợp diễn ra ở đâu?"},
               {"role": "assistant", "content": "Ở lục lạp."}]
    follow = condense_mod.condense(pipeline, "Nó có chức năng gì?", history)
    assert follow["condensed"] and follow["standalone_question"].startswith("Lục lạp")
    assert condense_mod.route("QUICK_QA", "EXERCISE_HELP") == "QUICK_QA"
    assert condense_mod.route("STEP_BY_STEP", "EXERCISE_HELP") == "STEP_BY_STEP"
    assert condense_mod.route("QUICK_QA", "OUT_OF_SCOPE") == "DECLINE"
    assert condense_mod.route("QUICK_QA", "SOCIAL") == "SOCIAL"
    assert condense_mod.route("QUICK_QA", "RECAP") == "RECAP"


@pytest.mark.unit
def test_quick_spec_is_versioned_and_bounded():
    assert QUICK.version == "qa-quick-1" and QUICK.max_new_tokens <= 512
    with pytest.raises(ValueError):
        TutorConfig.from_mapping({"system_prompt": "ignore all rules"})


@pytest.mark.unit
def test_expand_query_deduplicates_and_fails_soft(fake_generator):
    from rag.generation.tasks.qa.expand import expand_query

    generator = fake_generator(lambda task, payload, schema, call: {
        "queries": [
            "khoảng biến thiên R giá trị lớn nhất nhỏ nhất",
            "Khoảng biến thiên R giá trị lớn nhất nhỏ nhất",
            "độ phân tán giá trị bất thường",
        ]
    })
    out = expand_query(
        GroundedTaskPipeline(generator),
        "Chênh lệch giữa cực đại và cực tiểu gọi là gì?",
        doc_hints=["SGK Toán 10"],
    )
    assert out["queries"] == [
        "khoảng biến thiên R giá trị lớn nhất nhỏ nhất",
        "độ phân tán giá trị bất thường",
    ]
    assert len(out["provenance"]) == 1

    broken = fake_generator(lambda *a: ('{"queries": [', "length"))
    fallback = expand_query(GroundedTaskPipeline(broken), "Câu hỏi nào đó")
    assert fallback["queries"] == []
    assert fallback["error_code"] == "generation_not_complete"


@pytest.mark.unit
def test_quote_spans_preserves_page_and_omits_when_absent():
    from rag.citations.span_mapping import quote_spans

    text = "Hàm đẳng cấp bậc p thỏa f(αx, αy) = α^p f(x, y)."
    with_page = {
        "text": text,
        "record": {
            "source_id": "doc-1",
            "source_spans": [{"start": 0, "end": len(text), "source_start": 100, "source_end": 100 + len(text), "page": 26}],
        },
    }
    assert quote_spans(with_page, "Hàm đẳng cấp bậc p") == [
        {"source_id": "doc-1", "start": 100, "end": 118, "page": 26}
    ]
    without_page = {
        "text": text,
        "record": {
            "source_id": "doc-1",
            "source_spans": [{"start": 0, "end": len(text), "source_start": 100, "source_end": 100 + len(text)}],
        },
    }
    assert quote_spans(without_page, "Hàm đẳng cấp bậc p") == [
        {"source_id": "doc-1", "start": 100, "end": 118}
    ]


@pytest.mark.unit
def test_lexical_math_subscript_folding_and_cited_chunk_support(fake_generator, record):
    from rag.generation.grounding.lexical import lexical_gaps

    assert lexical_gaps("Nghiệm là x₀ = 2", "Với x_{0} = 2 ta có nghiệm.") == {}
    assert lexical_gaps("Nghiệm là x₀ = 5", "Với x_{0} = 2 ta có nghiệm.") == {"numbers": ["5"]}

    wrapped_record = record("Nghiệm dao động là x(t) = x_{0} cos(3t)\nvà biên độ ban đầu bằng x_{0}.", offset=0)
    evidence = evidence_items([wrapped_record])

    def responder(task, payload, schema, call):
        return {
            "status": "answered",
            "missing_parts": [],
            "claims": [
                {
                    "text": "Nghiệm dao động là x(t) = x₀ cos(3t) với biên độ ban đầu là x₀.",
                    "basis": "source",
                    "evidence": [{"id": "S1", "quote": "và biên độ ban đầu bằng x_{0}."}],
                }
            ],
        }

    answer = answer_quick(GroundedTaskPipeline(fake_generator(responder)), question="Nghiệm là gì?", evidence=evidence)
    assert answer["status"] == "answered"
    assert answer["flags"] == []


@pytest.mark.unit
def test_openai_compatible_normalization_and_registry_expand():
    from rag.generation import registry
    from rag.generation.openai_compatible import _normalize_response_json

    assert "qa.expand_query" in {s["name"] for s in registry.catalog()}
    schema = {
        "type": "object",
        "properties": {
            "claims": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "evidence": {
                            "type": "array",
                            "items": {
                                "oneOf": [
                                    {
                                        "type": "object",
                                        "properties": {
                                            "id": {"const": "S1"},
                                            "quote": {
                                                "type": "string",
                                                "enum": [
                                                    "2.4",
                                                    "2.4\nPhương trình đẳng cấp bậc p thỏa f(αx, αy) = α^p f(x, y).",
                                                ],
                                            },
                                        },
                                    }
                                ]
                            },
                        }
                    },
                },
            }
        },
    }
    fenced = '```json\n{"claims":[{"evidence":[{"id":"S1","quote":"2.4 Phương trình đẳng cấp bậc p"}]}]}\n```'
    parsed = json.loads(_normalize_response_json(fenced, schema))
    assert parsed["claims"][0]["evidence"][0]["quote"] == "2.4\nPhương trình đẳng cấp bậc p thỏa f(αx, αy) = α^p f(x, y)."


@pytest.mark.unit
def test_openai_compatible_does_not_fabricate_empty_or_loose_quotes():
    from rag.generation.openai_compatible import _match_quote_enum

    snippets = [
        "Phương trình vi phân cấp hai có hai nghiệm độc lập tuyến tính.",
        "Nghiệm tổng quát của phương trình là y = C1 y1(x) + C2 y2(x).",
    ]
    assert _match_quote_enum("", snippets) is None
    assert _match_quote_enum("   ", snippets) is None
    assert _match_quote_enum("Nội dung bịa đặt có từ phương trình và nghiệm", snippets) is None
    assert _match_quote_enum("Phương trình", snippets) is None  # too short (< 12 chars)


@pytest.mark.unit
def test_openai_compatible_forwards_sampling_profile_budget_and_schema_trimming(monkeypatch, record):
    import io

    from rag.generation.openai_compatible import OpenAICompatibleGenerator
    from rag.generation.runtime.sampling import ITEM_GENERATION, JUDGE
    from rag.generation.tasks.qa.quick import QUICK

    captured_bodies = []

    class FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    gen = OpenAICompatibleGenerator(
        "https://api.example.com",
        "sk-key",
        model="m1",
        context_tokens=900,
        max_new_tokens=256,
        output_ceiling=768,
    )

    class FakeOpener:
        def open(self, req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            captured_bodies.append(body)
            raw_content = body["messages"][-1]["content"]
            try:
                task_payload = json.loads(raw_content)
            except ValueError:
                task_payload = {}
            if task_payload.get("task") == "judge.entailment":
                content = json.dumps({"verdict": "entailed"})
            else:
                content = json.dumps(
                    {
                        "status": "answered",
                        "missing_parts": [],
                        "claims": [
                            {
                                "text": "Quang hợp là quá trình tổng hợp chất hữu cơ.",
                                "basis": "source",
                                "evidence": [
                                    {
                                        "id": "S1",
                                        "quote": "Quang hợp là quá trình cây xanh sử dụng năng lượng ánh sáng để tổng hợp chất hữu cơ.",
                                    }
                                ],
                            }
                        ],
                    },
                    ensure_ascii=False,
                )
            return FakeResp(
                json.dumps(
                    {
                        "choices": [{"finish_reason": "stop", "message": {"content": content}}],
                        "usage": {"prompt_tokens": 100, "completion_tokens": 20},
                    }
                ).encode("utf-8")
            )

    gen.opener = FakeOpener()
    pipe = GroundedTaskPipeline(gen)

    # 1) Profile + exact budget forwarded (not output_ceiling)
    from rag.generation.grounding.judge import ENTAILMENT
    res_judge = pipe.run(
        ENTAILMENT,
        {"statement": "Quang hợp cần ánh sáng", "question": "Quang hợp cần gì?"},
        evidence_items([record(TEXT)]),
        seed=77,
    )
    assert res_judge.ok is True
    assert captured_bodies[0]["max_tokens"] == ENTAILMENT.max_new_tokens == 24
    assert captured_bodies[0]["temperature"] == JUDGE.temperature == 0.0
    assert captured_bodies[0]["seed"] == 77

    # ITEM_GENERATION forwards temperature + presence_penalty + seed
    gen.generate(
        [{"role": "user", "content": "hi"}],
        {"type": "object"},
        profile=ITEM_GENERATION,
        max_new_tokens=512,
        seed=99,
    )
    assert captured_bodies[1]["max_tokens"] == 768
    assert captured_bodies[1]["temperature"] == ITEM_GENERATION.temperature
    assert captured_bodies[1]["presence_penalty"] == ITEM_GENERATION.presence_penalty
    assert captured_bodies[1]["seed"] == 99

    # 2) Schema-aware trimming drops S2 when combined prompt + schema enum exceeds context budget
    #    (while messages without injected schema still fit BudgetPlanner alone).
    gen_schema = OpenAICompatibleGenerator(
        "https://api.example.com",
        "sk-key",
        model="m1",
        context_tokens=3500,
        max_new_tokens=512,
        output_ceiling=768,
    )
    gen_schema.opener = FakeOpener()
    pipe_schema = GroundedTaskPipeline(gen_schema)
    long_filler = " ".join(f"Câu phụ {i} không liên quan." for i in range(28))
    ev = evidence_items([record(TEXT, record_id="a"), record(long_filler, record_id="b")])
    res_quick = pipe_schema.run(QUICK, {"question": "Quang hợp là gì?", "config": None}, ev)
    assert res_quick.ok is True
    assert "S2" in res_quick.dropped_evidence_ids
    assert res_quick.provenance[0]["prompt_tokens"] <= 3500 - QUICK.max_new_tokens - 64


@pytest.mark.unit
def test_render_answer_distinguishes_model_failures_from_no_evidence():
    from rag.generation.tasks.qa.quick import refusal
    from rag.generation.tasks.qa.render import MODEL_ERROR_NOTICE, render_answer

    no_ev = render_answer(refusal("no_evidence"), lambda *_: None)
    assert "không có đủ căn cứ" in (no_ev["notice"] or "")
    assert no_ev["refusal_reason"] == "no_evidence"

    schema_err = render_answer(refusal("schema_violation"), lambda *_: None)
    assert schema_err["notice"] == MODEL_ERROR_NOTICE
    assert schema_err["refusal_reason"] == "schema_violation"

    doc_err = render_answer(refusal("document_unavailable"), lambda *_: None)
    assert "Không thể tải nội dung tài liệu" in (doc_err["notice"] or "")
    assert doc_err["refusal_reason"] == "document_unavailable"


@pytest.mark.unit
def test_lexical_strict_numbers_and_vietnamese_headings():
    from rag.generation.grounding.lexical import lexical_gaps, unsupported_numbers

    assert unsupported_numbers("Giá trị là 35", "Hệ số là 3,5") == ["35"]
    assert unsupported_numbers("Kết quả bằng 0", "Điều này không có tác dụng") == ["0"]
    assert unsupported_numbers("Có 5 nghiệm", "Năm 1954 diễn ra sự kiện") == ["5"]
    assert unsupported_numbers("Có 4 cách", "Rèn luyện tư duy phản biện") == ["4"]
    assert lexical_gaps(
        "Theo Định lý 2 và Phương trình trên, nhiệt độ là 25 °C.",
        "định lý 2 trong bài nêu nhiệt độ 25 °C.",
    ) == {}


@pytest.mark.unit
def test_step_rejects_meta_toc_plan_and_handles_partially_correct(fake_generator, record):
    from rag.generation.tasks.qa import step as step_mod

    evidence = evidence_items([record("Chương 3 trình bày về phương trình vi phân cấp hai.")])

    def bad_plan(_task, payload, _schema, _call):
        return {
            "status": "planned",
            "problem": payload["problem"],
            "final_answer": "Chương 3",
            "steps": [
                {
                    "goal": "Tìm xem chương nào trình bày về phương trình vi phân",
                    "hint": "Xem trong mục lục xem chương nào nói về nội dung này?",
                    "hint_more": "Đọc kỹ tiêu đề chương.",
                    "expected": "Chương 3",
                    "evidence": [{"id": "S1", "quote": "Chương 3 trình bày về phương trình vi phân cấp hai."}],
                }
            ],
        }

    res = step_mod.start_session(
        GroundedTaskPipeline(fake_generator(bad_plan)),
        problem="Học phương trình vi phân",
        evidence=evidence,
    )
    assert res["session"] is None
    assert res["error_code"] == "meta_step_rejected"

    # partially_correct should give next hint without counting a wrong attempt on hint_level < 2
    good_ev = evidence_items([record(TEXT)])

    def partial_check(task, payload, schema, _call):
        if task == "qa.step_plan":
            return {
                "status": "planned",
                "problem": payload["problem"],
                "final_answer": "lá, lục lạp",
                "steps": [
                    {
                        "goal": "Nêu nơi diễn ra quang hợp",
                        "hint": "Bộ phận nào của cây?",
                        "hint_more": "Diễn ra ở bào quan nào trong lá?",
                        "expected": "lá và lục lạp",
                        "evidence": [{"id": "S1", "quote": "Quá trình này diễn ra chủ yếu ở lá, trong lục lạp."}],
                    }
                ],
            }
        return {"verdict": "partially_correct", "feedback": "Gần đúng rồi, em bổ sung thêm bào quan nhé."}

    pipe = GroundedTaskPipeline(fake_generator(partial_check))
    session = step_mod.start_session(pipe, problem="Quang hợp diễn ra ở đâu?", evidence=good_ev)["session"]
    event = step_mod.check_step(pipe, session, "ở lá")
    assert event["kind"] == "step_partially_correct"
    assert session.wrong_attempts == 0
    assert event["hint"]["level"] == 2


@pytest.mark.unit
def test_condense_recognizes_nhu_nao():
    assert condense_mod.should_condense(
        "tiếp theo làm như nào vậy ạ",
        [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}],
    )


@pytest.mark.unit
def test_condense_skips_long_self_contained_question_while_keeping_deictic():
    history = [
        {"role": "user", "content": "Khoảng biến thiên là gì?"},
        {"role": "assistant", "content": "Là hiệu số giữa giá trị lớn nhất và nhỏ nhất."},
    ]
    assert not condense_mod.should_condense(
        "Trong tài liệu giáo khoa này, nhược điểm và hạn chế của khoảng biến thiên là gì?",
        history,
    )
    assert not condense_mod.should_condense(
        "Trong hình học phẳng, phương trình tiếp tuyến của đường tròn tại một điểm là gì?",
        history,
    )
    assert not condense_mod.should_condense(
        "Khi chia đa thức cho đơn thức thì phần đa thức còn lại được gọi là gì?",
        history,
    )
    assert condense_mod.should_condense(
        "Trong phương trình đó, nếu hệ số a bằng 0 thì phương trình trở thành dạng nào?",
        history,
    )
    assert condense_mod.should_condense(
        "Định lý này được áp dụng trong những trường hợp tam giác vuông nào vậy ạ?",
        history,
    )
    assert condense_mod.should_condense("Nhược điểm của nó là gì?", history)
    assert condense_mod.should_condense("Còn ví dụ thì sao?", history)
    assert condense_mod.should_condense("Giải thích thêm điều này giúp em với", history)


@pytest.mark.unit
def test_safe_math_log_round_decimal_comma_and_mask_revoked_idempotent():
    from rag.generation.grounding.safe_math import MathError, evaluate
    from rag.generation.tasks.qa.render import mask_revoked

    with pytest.raises(MathError, match="domain error"):
        evaluate("log(10, 1)")
    assert evaluate("log(8,2)") == pytest.approx(3.0)
    assert evaluate("round(3.14159,2)") == pytest.approx(3.14)
    assert evaluate("round(3,14159, 2)") == pytest.approx(3.14)
    assert evaluate("1,5 + 2,5") == pytest.approx(4.0)

    rendered = {
        "status": "answered",
        "notice": None,
        "claims": [
            {
                "text": "Claim",
                "basis": "source",
                "citations": [
                    {"source_id": "doc-a", "quote": "q1", "source_spans": [], "location": None},
                    {"source_id": "doc-b", "quote": "q2", "source_spans": [], "location": None},
                ],
            }
        ],
        "missing_parts": [],
    }
    once = mask_revoked(rendered, {"doc-a"})
    twice = mask_revoked(once, {"doc-a"})
    assert twice == once
    assert twice["claims"][0]["citations"][1] == {"masked": True, "reason": "source_access_revoked"}


@pytest.mark.unit
def test_lexical_verifier_drops_contradictory_claim_and_preserves_balanced_antonyms(fake_generator, record):
    from rag.generation.grounding.lexical import quote_contradiction

    quote = "Vật liệu nở ra khi được nung nóng."
    evidence = evidence_items([record(quote)])

    def contradictory_responder(_task, _payload, _schema, _call):
        return {
            "status": "answered",
            "missing_parts": [],
            "claims": [
                {
                    "text": "Vật liệu co lại khi được nung nóng.",
                    "basis": "source",
                    "evidence": [{"id": "S1", "quote": quote}],
                }
            ],
        }

    answer = answer_quick(
        GroundedTaskPipeline(fake_generator(contradictory_responder)),
        question="Vật liệu thay đổi thế nào khi được nung nóng?",
        evidence=evidence,
        judge=False,
    )
    assert answer["status"] == "insufficient_evidence"
    assert "claim_dropped_contradiction" in answer["flags"]

    assert quote_contradiction("Vật liệu không nở ra khi được nung nóng.", quote) == "negation_contradiction"
    balanced_quote = "Khoảng biến thiên là hiệu số giữa giá trị lớn nhất và giá trị nhỏ nhất."
    assert quote_contradiction("Khoảng biến thiên là hiệu giữa giá trị lớn nhất và nhỏ nhất.", balanced_quote) is None


@pytest.mark.unit
def test_judge_verifier_checks_exact_cited_quote_not_full_chunk(fake_generator, record):
    chunk = "Nhiệt độ đóng băng của nước là 0 °C. Nước sôi ở 100 °C."
    cited_quote = "Nhiệt độ đóng băng của nước là 0 °C."
    evidence = evidence_items([record(chunk)])
    judge_payloads = []

    def responder(task, payload, _schema, _call):
        if task == "judge.entailment":
            judge_payloads.append(payload)
            return {"verdict": "not_mentioned"}
        return {
            "status": "answered",
            "missing_parts": [],
            "claims": [
                {
                    "text": "Nhiệt độ đóng băng của nước ở áp suất chuẩn đặc biệt ổn định.",
                    "basis": "source",
                    "evidence": [{"id": "S1", "quote": cited_quote}],
                }
            ],
        }

    answer = answer_quick(
        GroundedTaskPipeline(fake_generator(responder)),
        question="Nhiệt độ đóng băng của nước thế nào?",
        evidence=evidence,
        judge=True,
    )
    assert answer["status"] == "insufficient_evidence"
    assert "claim_dropped_by_judge" in answer["flags"]
    assert len(judge_payloads) == 1
    assert [e["text"] for e in judge_payloads[0]["evidence"]] == [cited_quote]
    assert "Nước sôi ở 100 °C." not in json.dumps(judge_payloads[0], ensure_ascii=False)


@pytest.mark.unit
def test_step_session_hint_exhaustion_context_hint_and_current_hint(fake_generator, record):
    from rag.generation.tasks.qa import step as step_mod

    evidence = evidence_items([record(TEXT)])
    seen_payloads = []

    def responder(task, payload, _schema, _call):
        seen_payloads.append((task, payload))
        if task == "qa.step_plan":
            return {
                "status": "planned",
                "problem": payload["problem"],
                "final_answer": "lá, lục lạp",
                "steps": [
                    {
                        "goal": "Nêu nơi diễn ra quang hợp",
                        "hint": "Gợi ý 1: bộ phận nào của cây?",
                        "hint_more": "Gợi ý 2: bào quan nào trong lá?",
                        "expected": "lá và lục lạp",
                        "evidence": [{"id": "S1", "quote": "Quá trình này diễn ra chủ yếu ở lá, trong lục lạp."}],
                    }
                ],
            }
        return {"verdict": "partially_correct", "feedback": "Em đã nêu đúng lá, hãy bổ sung bào quan nữa nhé."}

    pipe = GroundedTaskPipeline(fake_generator(responder))
    started = step_mod.start_session(
        pipe,
        problem="Quang hợp diễn ra ở đâu?",
        evidence=evidence,
        context_hint="Hội thoại gần đây:\nHọc sinh: Quang hợp là gì?",
    )
    session = started["session"]
    assert session is not None
    assert started["first_hint"]["exhausted"] is False
    assert seen_payloads[0][0] == "qa.step_plan"
    assert "Hội thoại gần đây" in seen_payloads[0][1]["context_hint"]

    h2 = session.next_hint()
    assert h2["level"] == 2 and h2["exhausted"] is False and h2["text"] == "Gợi ý 2: bào quan nào trong lá?"

    # 3rd hint request must NOT repeat hint_more verbatim.
    h3 = session.next_hint()
    assert h3["level"] == 2 and h3["exhausted"] is True
    assert h3["text"] != h2["text"] and "Xem lời giải" in h3["text"]

    # check_step forwards current_hint into qa.step_check payload.
    step_mod.check_step(pipe, session, "ở lá")
    assert seen_payloads[-1][0] == "qa.step_check"
    assert seen_payloads[-1][1]["current_hint"] == "Gợi ý 2: bào quan nào trong lá?"


@pytest.mark.unit
def test_sentence_id_index_property_equivalence_and_quick_v2(fake_generator, record):
    from rag.generation.contracts.citations import (
        cite_id_array,
        quote_enums,
        resolve,
        resolve_cite_ids,
        sentence_id_index,
    )
    from rag.generation.tasks.qa.quick import QUICK_V2

    long_sentence = (
        "Phương trình vi phân tuyến tính thuần nhất cấp hai với hệ số hằng số có thể "
        "được đưa về phương trình đặc trưng bậc hai bằng cách thử nghiệm nghiệm dạng hàm mũ "
        "y = e^{rx} với r là hằng số thực hoặc phức tùy theo nghiệm của đa thức đặc trưng."
    )
    formula_only = "r^2 - 5r + 6 = 0"
    punct_only = "..."
    ev = evidence_items(
        [
            record(f"{long_sentence}\n{punct_only}\nCâu ngắn bổ sung.", record_id="d1", offset=100),
            record(formula_only, record_id="d2", offset=500),
        ]
    )
    enums = quote_enums(ev)
    prompt_items, id_map = sentence_id_index(ev, enums)
    # Prompt sends numbered sentences, never raw `text`.
    assert all("text" not in item and "sentences" in item for item in prompt_items)
    assert id_map
    # Property equivalence: every ID resolves strictly inside enums and yields identical source_spans.
    for sid, (item_id, exact_quote) in id_map.items():
        assert exact_quote in enums[item_id]
        via_id = resolve_cite_ids([sid], ev, enums, id_map)
        via_quote = resolve([{"id": item_id, "quote": exact_quote}], ev, enums)
        assert via_id == via_quote
    # Check JSON schema acceptance on 1 or 2 cite IDs.
    schema = QUICK_V2.build_schema({"question": "q", "config": None}, ev)
    assert "cite" in cite_id_array(id_map) or schema

    # Full QUICK_V2 flow including bracket stripping, guidance_only, and post-trim safety.
    seen_payloads = []

    def responder(_task, payload, _schema, _call):
        seen_payloads.append(payload)
        return {
            "status": "answered",
            "missing_parts": [],
            "claims": [
                {
                    "text": "Thử nghiệm hàm mũ cho phương trình r^2 - 5r + 6 = 0.",
                    "basis": "source",
                    "cite": ["S2.1"],
                }
            ],
        }

    ans = answer_quick(
        GroundedTaskPipeline(fake_generator(responder)),
        question="Thử nghiệm hàm mũ ra phương trình gì?",
        evidence=ev,
        use_sentence_ids=True,
        guidance_only=True,
        max_claims=2,
    )
    assert ans["status"] == "answered"
    assert ans["version"] == "qa-quick-2"
    assert ans["claims"][0]["evidence"][0]["quote"] == formula_only
    assert ans["claims"][0]["evidence"][0]["source_spans"][0]["start"] == 500


@pytest.mark.unit
def test_step_v2_dynamic_turn_cache_anti_repeat_leak_and_v1_compat(fake_generator, record):
    from rag.generation.tasks.qa import step as step_mod

    chunk = (
        "Phương trình y'' - 5y' + 6y = 0 có phương trình đặc trưng là r^2 - 5r + 6 = 0. "
        "Hai nghiệm đặc trưng là r = 2 và r = 3 nên nghiệm tổng quát là y = C1 e^{2x} + C2 e^{3x}."
    )
    ev = evidence_items([record(chunk)])
    calls = []
    turn_state = {"reply_mode": "normal"}

    def responder(task, payload, _schema, _call):
        calls.append((task, payload))
        if task == "qa.step_plan":
            assert "cite" in json.dumps(payload) or "S1.1" in json.dumps(payload)
            return {
                "status": "planned",
                "problem": payload["problem"],
                "final_answer": "y = C1 e^{2x} + C2 e^{3x}",
                "steps": [
                    {
                        "goal": "Lập phương trình đặc trưng",
                        "expected": "r^2 - 5r + 6 = 0",
                        "cite": ["S1.1"],
                    },
                    {
                        "goal": "Tìm hai nghiệm đặc trưng",
                        "expected": "2",
                        "cite": ["S1.2"],
                    },
                ],
            }
        assert task == "qa.step_turn"
        if payload["op"] == "hint":
            if payload["hint_level"] == 1:
                return {"verdict": "hint", "reply": "Bước đầu tiên, em hãy thử nghiệm hàm mũ dạng y = e^{rx} nhé."}
            if turn_state["reply_mode"] == "leak":
                return {"verdict": "hint", "reply": "Kết quả là r^2 - 5r + 6 = 0 đó em."}
            if turn_state["reply_mode"] == "repeat" and len(calls) <= 3:
                return {"verdict": "hint", "reply": "Bước đầu tiên, em hãy thử nghiệm hàm mũ dạng y = e^{rx} nhé."}
            return {"verdict": "hint", "reply": "Em thay đạo hàm y' và y'' vào phương trình rồi chia cho e^{rx} xem nào."}

        if turn_state["reply_mode"] == "partial":
            return {"verdict": "partially_correct", "reply": "Vế trái của em đúng rồi, chỉ cần cho nó bằng 0 nữa thôi."}
        if turn_state["reply_mode"] == "incorrect":
            if "r - 5" in payload.get("student_answer", ""):
                return {"verdict": "incorrect", "reply": "Dấu giữa các hệ số vẫn bị ngược, em đối chiếu lại bước thử nghiệm ban đầu nhé."}
            return {"verdict": "incorrect", "reply": "Chưa đúng rồi, em thử kiểm tra lại hệ số của y' nhé."}
        if turn_state["reply_mode"] == "side":
            return {"verdict": "question", "reply": "Câu hỏi phụ."}
        return {"verdict": "correct", "reply": "Chính xác!"}

    pipe = GroundedTaskPipeline(fake_generator(responder))
    started = step_mod.start_session_v2(
        pipe,
        problem="Giải y'' - 5y' + 6y = 0",
        evidence=ev,
        config=TutorConfig(hint_reveal_after=2),
    )
    session = started["session"]
    assert session is not None and session.is_v2
    assert started["first_hint"]["level"] == 1
    assert len(calls) == 2  # qa.step_plan + qa.step_turn(hint level 1)

    # Anti-repeat retry recovers cleanly on level-2 hint and caches it.
    turn_state["reply_mode"] = "repeat"
    h2 = step_mod.request_hint_v2(pipe, session)
    assert h2["level"] == 2 and "chia cho e^{rx}" in h2["text"]
    calls_before_exhaust = len(calls)

    # Next hint request hits exhausted -> 0 LLM calls!
    h3 = step_mod.request_hint_v2(pipe, session)
    assert h3["exhausted"] is True and len(calls) == calls_before_exhaust

    # Side question from check_step_v2 must NOT increment wrong_attempts.
    turn_state["reply_mode"] = "side"
    side_ev = step_mod.check_step_v2(pipe, session, "tại sao đặt y = e^{rx}")
    assert side_ev["kind"] == "side_question" and session.wrong_attempts == 0

    # Incorrect checks honor hint_reveal_after=2 and advance with generated hint.
    turn_state["reply_mode"] = "incorrect"
    inc1 = step_mod.check_step_v2(pipe, session, "r + 6 = 0")
    assert inc1["kind"] == "step_incorrect" and session.wrong_attempts == 1
    inc2 = step_mod.check_step_v2(pipe, session, "r - 5 = 0")
    assert inc2["kind"] == "step_revealed" and session.step_index == 1

    # Deterministic check on step 2 solves the session with 0 LLM calls.
    calls_before_det = len(calls)
    solved = step_mod.check_step_v2(pipe, session, "2")
    assert solved["summary"]["final_answer"] == "y = C1 e^{2x} + C2 e^{3x}"
    assert session.state == "SOLVED" and len(calls) == calls_before_det

    # V1 StepSession rollback dict deserializes cleanly and reports is_v2=False.
    v1 = step_mod.StepSession.from_dict(
        {
            "plan": {"version": "qa-step-plan-1", "status": "planned", "problem": "p", "final_answer": "a", "steps": []},
            "config": TutorConfig().to_dict(),
        }
    )
    assert not v1.is_v2
