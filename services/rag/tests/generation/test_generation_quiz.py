import pytest

from rag.generation import registry
from rag.generation.contracts.evidence import evidence_items
from rag.generation.contracts.schema_subset import SchemaViolation, check
from rag.generation.eval.metrics import qa_report, quiz_report
from rag.generation.grounding.lexical import unsupported_numbers
from rag.generation.grounding.safe_math import MathError, evaluate, parse_number
from rag.generation.pipeline import GroundedTaskPipeline
from rag.generation.tasks.qa import step as step_mod
from rag.generation.tasks.qa.explain import explain_mistake
from rag.generation.tasks.quiz import review
from rag.generation.tasks.quiz.assemble import assemble, near_duplicates, parallel_forms
from rag.generation.tasks.quiz.blueprint import parse_quiz_spec
from rag.generation.tasks.quiz.items import build_schema as item_schema
from rag.generation.tasks.quiz.job import regenerate, run_job
from rag.generation.tasks.quiz.knowledge_units import build_knowledge_units

PHYS = ("Vận tốc cho biết mức độ nhanh hay chậm của chuyển động. "
        "Công thức tính vận tốc là v = s / t, trong đó s là quãng đường và t là thời gian. "
        "Đơn vị vận tốc thường dùng là m/s và km/h. "
        "Một ô tô đi quãng đường 120 km trong 2 giờ thì có vận tốc 60 km/h.")
EXERCISE = "Bài 1. Một người đi xe đạp 15 km trong 1 giờ. Tính vận tốc."


def tokens(text):
    return len(text) // 4 + 1


def quotes_in(schema):
    """All quote enum values offered anywhere in a schema."""
    found = []

    def walk(node):
        if isinstance(node, dict):
            if "enum" in node and node.get("maxLength") == 160:
                found.extend(node["enum"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(schema)
    return found


def pick(schema, fragment):
    return next(q for q in quotes_in(schema) if fragment in q)


def quiz_responder(distractor_entailed=False):
    def respond(task, payload, schema, call):
        if task == "quiz.fact_extract":
            return {"facts": [
                {"statement": "Công thức tính vận tốc là v = s / t.", "kind": "definition", "level_hint": "biet",
                 "quotes": [{"id": "S1", "quote": pick(schema, "Công thức tính vận tốc")}]},
                {"statement": "Đơn vị vận tốc thường dùng là m/s và km/h.", "kind": "property", "level_hint": "biet",
                 "quotes": [{"id": "S1", "quote": pick(schema, "Đơn vị vận tốc")}]},
                {"statement": "Ô tô đi 120 km trong 2 giờ có vận tốc 60 km/h.", "kind": "example",
                 "level_hint": "van_dung", "quotes": [{"id": "S1", "quote": pick(schema, "120 km")}]},
                {"statement": "Ô tô đi 120 km trong 3 giờ.", "kind": "example", "level_hint": "biet",
                 "quotes": [{"id": "S1", "quote": pick(schema, "Đơn vị vận tốc")}]},   # invented number
            ]}
        if task == "quiz.item.single_choice":
            return {"stem": "Đơn vị nào sau đây là đơn vị của vận tốc?", "correct_answer": "km/h",
                    "distractors": [{"text": "km", "misconception": "nhầm với đơn vị quãng đường"},
                                    {"text": "giờ", "misconception": "nhầm với đơn vị thời gian"},
                                    {"text": "N", "misconception": "nhầm với đơn vị lực"}],
                    "explanation": "Vận tốc đo bằng quãng đường chia thời gian nên có đơn vị km/h.",
                    "evidence": [{"id": "S1", "quote": pick(schema, "Đơn vị vận tốc")}]}
        if task == "quiz.item.true_false_4":
            return {"context": "Xét chuyển động của một ô tô.", "explanation": "Dựa vào công thức v = s / t.",
                    "statements": [
                        {"text": "Công thức tính vận tốc là v = s / t.", "truth": True,
                         "evidence": [{"id": "S1", "quote": pick(schema, "Công thức tính vận tốc")}]},
                        {"text": "Ô tô đi 120 km trong 2 giờ có vận tốc 60 km/h.", "truth": True,
                         "evidence": [{"id": "S1", "quote": pick(schema, "120 km")}]},
                        {"text": "Công thức tính vận tốc là v = s × t.", "truth": False,
                         "perturbation": "relation_reverse",
                         "evidence": [{"id": "S1", "quote": pick(schema, "Công thức tính vận tốc")}]},
                        {"text": "Ô tô đi 120 km trong 2 giờ có vận tốc 40 km/h.", "truth": False,
                         "perturbation": "number_change",
                         "evidence": [{"id": "S1", "quote": pick(schema, "120 km")}]}]}
        if task == "quiz.item.short_answer":
            return {"stem": "Ô tô đi 120 km trong 2 giờ. Vận tốc của ô tô là bao nhiêu km/h?",
                    "answer": {"kind": "number", "value": "60", "unit": "km/h", "tolerance": 0,
                               "computation": "120 / 2"},
                    "explanation": "v = s / t = 120 / 2 = 60 km/h.",
                    "evidence": [{"id": "S1", "quote": pick(schema, "120 km")}]}
        if task == "quiz.item.short_essay":
            return {
                "stem": "Giải thích cách xác định vận tốc khi biết quãng đường và thời gian.",
                "rubric": "Giáo viên xem xét việc nêu đúng mối quan hệ giữa quãng đường, thời gian và vận tốc.",
                "model_answer": "Vận tốc cho biết mức độ nhanh hay chậm của chuyển động và bằng quãng đường đi được chia cho thời gian đi hết quãng đường đó ($v = s/t$).",
                "evidence": [{"id": "S1", "quote": pick(schema, "Công thức tính vận tốc")}],
            }
        if task == "judge.entailment":
            statement = payload["statement"]
            if "v = s × t" in statement or "40 km/h" in statement:
                return {"verdict": "contradicted"}
            if statement in ("km", "giờ", "N"):
                return {"verdict": "entailed" if distractor_entailed and statement == "km" else "contradicted"}
            return {"verdict": "entailed"}
        if task == "quiz.solver":
            question = payload["question"]
            if question["type"] == "single_choice":
                return {"choice": next(o["label"] for o in question["options"] if o["text"] == "km/h")}
            if question["type"] == "true_false_4":
                return {"answers": [True, True, False, False]}
            return {"answer": "60 km/h"}
        raise AssertionError(task)
    return respond


def spec_data(**overrides):
    data = {"class_id": "class-1", "purpose": "PRACTICE", "grade": 8, "subject": "Vật lí",
            "scope": [{"document_version_id": "doc-v1", "section_paths": [["Chương 1"]]}],
            "matrix": [{"section": "Bài 2", "type": "single_choice", "level": "biet", "count": 1},
                       {"section": "Bài 2", "type": "true_false_4", "level": "hieu", "count": 1},
                       {"section": "Bài 2", "type": "short_answer", "level": "van_dung", "count": 1}]}
    data.update(overrides)
    return data


def units(record):
    return build_knowledge_units(
        [record(PHYS, section_path=("Chương 1", "Bài 2"), record_id="a"),
         record(EXERCISE, section_path=("Chương 1", "Bài 2"), record_id="b", offset=500)],
        count_tokens=tokens, max_tokens=400, is_exercise=lambda r: r["text"].startswith("Bài 1."))


@pytest.mark.unit
def test_quiz_job_end_to_end(fake_generator, record):
    generator = fake_generator(quiz_responder())
    pipeline = GroundedTaskPipeline(generator)
    spec = parse_quiz_spec(spec_data())
    kus = units(record)
    assert [u.exercise for u in kus] == [False, True]
    cache, events = {}, []
    job = run_job(pipeline, spec, kus, job_id="job-1", fact_cache=cache, progress=events.append)

    assert job["shortages"] == [] and job["status_counts"] == {"PASSED": 3}
    by_type = {d["type"]: d for d in job["drafts"]}
    single = by_type["single_choice"]["item"]
    assert single["correct_answer"] == "km/h" and single["evidence"][0]["source_spans"]
    assert by_type["short_answer"]["item"]["answer"]["computation_verified"] is True
    layout = next(l for l in job["layouts"] if l["type"] == "single_choice")
    assert [o["text"] for o in layout["options"] if o["correct"]] == ["km/h"]
    assert layout["key"] == [o["label"] for o in layout["options"] if o["correct"]]
    # invented-number fact was dropped by the lexical verifier, exercise unit never sent
    facts = next(iter(cache.values()))
    assert len(facts) == 3
    fact_calls = [c for c in generator.calls if c["task"] == "quiz.fact_extract"]
    assert len(fact_calls) == 1 and "Bài 1." not in str(fact_calls[0]["payload"])
    item_calls = [c for c in generator.calls if c["task"].startswith("quiz.item")]
    assert {c["profile"] for c in item_calls} == {"item_generation"}
    assert max(c["max_new_tokens"] for c in item_calls) == 768
    assert events[0]["kind"] == "facts_ready" and events[-1]["done"] == 3

    # Resume: completed drafts are not regenerated, cached facts are reused.
    before = len(generator.calls)
    again = run_job(pipeline, spec, kus, job_id="job-1", fact_cache=cache,
                    completed={d["slot_id"]: d for d in job["drafts"]})
    assert len(generator.calls) == before and again["status_counts"] == {"PASSED": 3}


@pytest.mark.unit
def test_entailed_distractor_rejects_after_retries(fake_generator, record):
    spec = parse_quiz_spec(spec_data(matrix=[{"section": "Bài 2", "type": "single_choice",
                                              "level": "biet", "count": 1}]))
    generator = fake_generator(quiz_responder(distractor_entailed=True))
    job = run_job(GroundedTaskPipeline(generator), spec, units(record), job_id="job-2")
    draft = job["drafts"][0]
    assert draft["status"] == "REJECTED_AUTO" and draft["error_code"] == "distractor_entailed"
    assert draft["attempts"] == 3 and len({r["sampling"]["seed"] for r in draft["generation_records"]}) == 3
    assert job["layouts"] == []


@pytest.mark.unit
def test_item_grammar_enforces_structure(record):
    kus = units(record)
    evidence = [kus[0].evidence()]
    tf = item_schema({"type": "true_false_4", "level": "hieu"}, evidence)
    quote = quotes_in(tf)[0]
    stmt = {"text": "Một mệnh đề bất kỳ", "truth": False, "evidence": [{"id": "S1", "quote": quote}]}
    with pytest.raises(SchemaViolation):   # false statement must name its perturbation
        check({"context": "c", "explanation": "e", "statements": [stmt] * 4}, tf)
    mc = item_schema({"type": "multiple_choice", "level": "biet", "option_count": 4}, evidence)
    base = {"stem": "Chọn các phát biểu đúng", "explanation": "e",
            "evidence": [{"id": "S1", "quote": quote}]}
    d = {"text": "x", "misconception": "m"}
    check({**base, "correct_answers": ["a", "b"], "distractors": [d, d]}, mc)
    with pytest.raises(SchemaViolation):   # 3 correct + 2 distractors = 5 options != 4
        check({**base, "correct_answers": ["a", "b", "c"], "distractors": [d, d]}, mc)


@pytest.mark.unit
def test_review_lifecycle_and_export(fake_generator, record):
    spec = parse_quiz_spec(spec_data(matrix=[{"section": "Bài 2", "type": "single_choice",
                                              "level": "biet", "count": 1}]))
    pipeline = GroundedTaskPipeline(fake_generator(quiz_responder()))
    kus = units(record)
    job = run_job(pipeline, spec, kus, job_id="job-3")
    draft = job["drafts"][0]
    with pytest.raises(ValueError):
        review.export_payload(draft, job={"id": "job-3"}, approved_by="t1")
    with pytest.raises(ValueError):
        review.review(draft, "reject", reviewer_id="t1", reason="free text")
    edited = {**draft["item"], "correct_answer": "m/s"}
    accepted = review.review(draft, "edit", reviewer_id="t1", edited_item=edited)
    payload = review.export_payload(accepted, job={"id": "job-3"}, approved_by="t1")
    assert payload["idempotency_key"] == draft["id"] and payload["edited_after_generation"] is True
    assert payload["generated_by"] == "AI" and payload["sources"][0]["source_id"] == "doc-v1"
    assert "evidence" not in payload["item"]

    marked = review.review(draft, "regenerate", reviewer_id="t1")
    fresh = regenerate(pipeline, spec, marked, kus[0], [], verify="basic")
    assert fresh["regenerations"] == 1 and fresh["seed"] != draft["seed"]


@pytest.mark.unit
def test_assemble_balances_key_positions():
    item = {"type": "single_choice", "stem": "s", "correct_answer": "K", "explanation": "e",
            "distractors": [{"text": t, "misconception": "m"} for t in "xyz"]}
    layouts = assemble([{"slot_id": str(i), "item": item} for i in range(40)], seed=7)
    positions = [l["key"][0] for l in layouts]
    assert {positions.count(p) for p in "ABCD"} == {10}
    assert all(l["options"]["ABCD".index(l["key"][0])]["text"] == "K" for l in layouts)


@pytest.mark.unit
def test_short_essay_generation_is_grounded_and_never_contains_an_answer_key(fake_generator, record):
    generator = fake_generator(quiz_responder())
    pipeline = GroundedTaskPipeline(generator)
    spec = parse_quiz_spec(
        spec_data(
            matrix=[{"section": "Bài 2", "type": "short_essay", "level": "hieu", "count": 1}]
        )
    )
    job = run_job(pipeline, spec, units(record), job_id="essay-job", verify="full")

    assert job["status_counts"] == {"PASSED": 1}
    item = job["drafts"][0]["item"]
    assert item["type"] == "short_essay"
    assert item["rubric"].startswith("Giáo viên xem xét")
    assert item["model_answer"] and item["model_answer"] != item["rubric"]
    assert item["evidence"] and "answer" not in item and "answer_key" not in item
    layout = job["layouts"][0]
    assert layout["type"] == "short_essay"
    assert "key" not in layout and "answer" not in layout
    assert layout["rubric"] == item["rubric"]
    assert layout["model_answer"] == item["model_answer"]


@pytest.mark.unit
def test_short_essay_generation_is_structured_grounded_and_contains_no_answer_key(fake_generator, record):
    generator = fake_generator(quiz_responder())
    pipeline = GroundedTaskPipeline(generator)
    spec = parse_quiz_spec(
        spec_data(
            matrix=[{"section": "Bài 2", "type": "short_essay", "level": "hieu", "count": 1}]
        )
    )
    job = run_job(pipeline, spec, units(record), job_id="essay-job", verify="basic")

    assert job["status_counts"] == {"PASSED": 1}
    item = job["drafts"][0]["item"]
    assert item["type"] == "short_essay"
    assert item["rubric"].startswith("Giáo viên xem xét")
    assert item["model_answer"] and item["model_answer"] != item["rubric"]
    assert item["evidence"] and "answer" not in item and "answer_key" not in item
    layout = job["layouts"][0]
    assert layout["type"] == "short_essay"
    assert "key" not in layout and "answer" not in layout
    assert layout["rubric"] == item["rubric"]
    assert layout["model_answer"] == item["model_answer"]


@pytest.mark.unit
def test_dedup_and_parallel_forms():
    dups = near_duplicates([("a", "Vận tốc là gì?"), ("b", "Vận tốc là gì ?"), ("c", "Lực là gì?")])
    assert dups and dups[0][:2] == ("b", "a")
    bank = [{"item_id": f"i{n}", "type": "single_choice", "level": "biet", "section": "Bài 2"} for n in range(5)]
    forms = parallel_forms(bank, [{"section": "Bài 2", "type": "single_choice", "level": "biet", "count": 2}],
                           forms=2, seed=1)
    assert not set(forms["forms"][0]) & set(forms["forms"][1]) and forms["shortages"] == []


@pytest.mark.unit
def test_quiz_spec_validation():
    with pytest.raises(ValueError):
        parse_quiz_spec(spec_data(grade=5))
    with pytest.raises(ValueError):
        parse_quiz_spec(spec_data(matrix=[{"section": "x", "type": "essay", "level": "biet", "count": 1}]))
    with pytest.raises(ValueError):
        parse_quiz_spec({**spec_data(), "system_prompt": "x"})


@pytest.mark.unit
def test_safe_math_and_numbers():
    assert evaluate("120 / 2") == 60 and evaluate("2^3 + sqrt(16)") == 12
    assert evaluate("3,5 × 2") == 7
    for bad in ("__import__('os')", "(1).__class__", "9**9**9", "a + 1", "[1, 2]"):
        with pytest.raises(MathError):
            evaluate(bad)
    assert parse_number("1.000.000,5") == 1000000.5 and parse_number("3,5") == 3.5
    assert unsupported_numbers("Có 25 °C và 3,5 kg", "nhiệt độ 25 °C, khối lượng 3.5 kg") == []
    assert unsupported_numbers("năm 1945", "năm 1954") == ["1945"]


@pytest.mark.unit
def test_step_by_step_session(fake_generator, record):
    evidence = evidence_items([record(PHYS)])

    def responder(task, payload, schema, call):
        if task == "qa.step_plan":
            return {"status": "planned", "problem": payload["problem"], "final_answer": "15 km/h", "steps": [
                {"goal": "Chọn công thức", "hint": "Vận tốc liên hệ với quãng đường và thời gian thế nào?",
                 "hint_more": "Nhớ lại công thức trong bài", "expected": "v = s / t",
                 "evidence": [{"id": "S1", "quote": pick(schema, "Công thức tính vận tốc")}]},
                {"goal": "Thay số", "hint": "Quãng đường và thời gian là bao nhiêu?",
                 "hint_more": "Chia quãng đường cho thời gian", "expected": "15",
                 "evidence": [{"id": "S1", "quote": pick(schema, "Công thức tính vận tốc")}]}]}
        if task == "qa.step_check":
            if payload["student_answer"] == "v bằng s chia t":
                return {"verdict": "correct", "feedback": "Đúng rồi!"}
            return {"verdict": "incorrect", "feedback": "Em xem lại phép chia nhé."}
        raise AssertionError(task)

    pipeline = GroundedTaskPipeline(fake_generator(responder))
    started = step_mod.start_session(pipeline, problem="Đi 15 km trong 1 giờ. Tính vận tốc.",
                                     evidence=evidence, config={"hint_reveal_after": 2})
    session = started["session"]
    assert started["first_hint"]["level"] == 1
    assert "expected" not in str(session.public_view()) and "15 km/h" not in str(session.public_view())
    event = step_mod.check_step(pipeline, session, "v bằng s chia t")
    assert event["kind"] == "step_correct" and event["method"] == "model"
    # The plan's "15" is unverified, so a numeric mismatch is graded by the model.
    wrong = step_mod.check_step(pipeline, session, "20")
    assert wrong["kind"] == "step_incorrect" and wrong["method"] == "model"
    assert wrong["hint"]["level"] == 2
    revealed = step_mod.check_step(pipeline, session, "30")
    assert revealed["kind"] == "step_revealed" and revealed["summary"]["final_answer"] == "15 km/h"
    restored = step_mod.StepSession.from_dict(session.to_dict())
    assert restored.state == "SOLVED"
    locked = step_mod.StepSession(plan=session.plan, config={**session.config, "allow_solution_reveal": False})
    with pytest.raises(PermissionError):
        locked.reveal_solution()


@pytest.mark.unit
def test_explain_mistake_falls_back_to_approved_explanation(fake_generator, record):
    evidence = evidence_items([record(PHYS)])
    pipeline = GroundedTaskPipeline(fake_generator(lambda *a: ("{", "length")))
    out = explain_mistake(pipeline, question="Đơn vị vận tốc?", student_choice="km", correct_answer="km/h",
                          pinned_evidence=evidence, approved_explanation="Vận tốc = quãng đường / thời gian.")
    assert out["fallback"] and out["explanation"].startswith("Vận tốc")


@pytest.mark.unit
def test_registry_and_metrics():
    names = {s["name"] for s in registry.catalog()}
    assert {"qa.quick", "qa.condense", "qa.step_plan", "quiz.fact_extract", "quiz.item.true_false_4",
            "quiz.solver", "judge.entailment"} <= names
    assert registry.get("qa.quick").version == "qa-quick-1"
    report = qa_report([{"answerable": False, "status": "insufficient_evidence"},
                        {"answerable": True, "status": "answered",
                         "citations": [{"supports": True, "class_ok": True}],
                         "claims": [{"basis": "source", "grounded": True}]}])
    assert report["correct_refusal_rate"] == 1.0 and report["cross_class_leaks"] == 0
    gate = quiz_report([{"id": "d1", "status": "ACCEPTED", "flags": []}], [{"draft_id": "d1", "key_correct": False}])
    assert gate["release_gate_ok"] is True   # ACCEPTED (not PASSED) -> not counted as unflagged PASSED


_TIMING_KEYS = {"seconds", "queue_wait_seconds"}


def _without_timing(value):
    """Wall-clock fields differ between runs; everything else must match exactly."""
    if isinstance(value, dict):
        return {k: _without_timing(v) for k, v in value.items() if k not in _TIMING_KEYS}
    if isinstance(value, list):
        return [_without_timing(v) for v in value]
    return value


@pytest.mark.unit
def test_run_job_parallel_slots_match_sequential_and_execute_concurrently(record):
    import threading
    import time

    from tests.generation.conftest import FakeGenerator

    from rag.generation.runtime.scheduler import SlotScheduler

    text_a = (
        "Vận tốc cho biết mức độ nhanh hay chậm của chuyển động. "
        "Công thức tính vận tốc là v = s / t, trong đó s là quãng đường và t là thời gian."
    )
    text_b = (
        "Đơn vị vận tốc thường dùng là m/s và km/h trong vật lí phổ thông. "
        "Một ô tô đi quãng đường 120 km trong 2 giờ thì có vận tốc 60 km/h."
    )
    kus = build_knowledge_units(
        [
            record(text_a, section_path=("Chương 1", "Bài 2"), record_id="a"),
            record(text_b, section_path=("Chương 1", "Bài 2"), record_id="b", offset=500),
        ],
        count_tokens=tokens,
        max_tokens=400,
    )
    spec = parse_quiz_spec(
        spec_data(
            matrix=[
                {"section": "Bài 2", "type": "single_choice", "level": "biet", "count": 2},
                {"section": "Bài 2", "type": "short_answer", "level": "van_dung", "count": 2},
            ]
        )
    )
    base_responder = quiz_responder()
    state_lock = threading.Lock()
    active = 0
    max_active = 0

    def timed_responder(task, payload, schema, call):
        nonlocal active, max_active
        with state_lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.03)
        try:
            return base_responder(task, payload, schema, call)
        finally:
            with state_lock:
                active -= 1

    seq_pipe = GroundedTaskPipeline(FakeGenerator(base_responder), scheduler=SlotScheduler(1))
    seq = run_job(seq_pipe, spec, kus, job_id="job-par", seed=42, max_workers=1)

    par_events = []
    par_pipe = GroundedTaskPipeline(FakeGenerator(timed_responder), scheduler=SlotScheduler(4))
    par = run_job(par_pipe, spec, kus, job_id="job-par", seed=42, progress=par_events.append)

    assert max_active >= 2
    assert [d["slot_id"] for d in par["drafts"]] == [d["slot_id"] for d in seq["drafts"]]
    assert _without_timing([d["item"] for d in par["drafts"]]) == _without_timing(
        [d["item"] for d in seq["drafts"]]
    )
    assert par["layouts"] == seq["layouts"]
    assert par["status_counts"] == seq["status_counts"]
    assert par["key_positions"] == seq["key_positions"]
    assert len(seq["drafts"]) >= 3
    item_dones = [e["done"] for e in par_events if e["kind"] == "item_done"]
    assert item_dones == list(range(1, len(seq["drafts"]) + 1))

    completed = {d["slot_id"]: d for d in seq["drafts"][1:]}
    seq_resume_events = []
    seq_resume = run_job(
        seq_pipe,
        spec,
        kus,
        job_id="job-par",
        seed=42,
        completed=completed,
        progress=seq_resume_events.append,
        max_workers=1,
    )
    par_resume_events = []
    par_resume = run_job(
        par_pipe,
        spec,
        kus,
        job_id="job-par",
        seed=42,
        completed=completed,
        progress=par_resume_events.append,
    )
    assert [e["done"] for e in seq_resume_events if e["kind"] == "item_done"] == [len(seq["drafts"])]
    assert [e["done"] for e in par_resume_events if e["kind"] == "item_done"] == [len(seq["drafts"])]
    assert _without_timing(seq_resume["drafts"]) == _without_timing(par_resume["drafts"])


@pytest.mark.unit
def test_run_job_parallel_fact_extraction_cancels_remaining_futures_on_error(record):
    import threading
    import time

    from tests.generation.conftest import FakeGenerator

    from rag.generation.contracts.errors import GenerationUnavailable
    from rag.generation.runtime.scheduler import SlotScheduler

    units = build_knowledge_units(
        [
            record(
                f"Định nghĩa {i}. Đại lượng số {i} bằng {i * 10} trong hệ đo lường chuẩn.",
                section_path=("Chương 1", f"Bài {i + 1}"),
                record_id=f"u-{i}",
                offset=i * 200,
            )
            for i in range(8)
        ],
        count_tokens=tokens,
        max_tokens=400,
    )
    assert len(units) == 8
    spec = parse_quiz_spec(
        spec_data(matrix=[{"section": "Chương 1", "type": "single_choice", "level": "biet", "count": 1}])
    )
    lock = threading.Lock()
    calls = 0

    def fail_first_responder(task, payload, schema, call):
        nonlocal calls
        with lock:
            calls += 1
            index = calls
        if index == 1:
            raise OSError("backend down")
        time.sleep(0.08)
        return quiz_responder()(task, payload, schema, call)

    pipe = GroundedTaskPipeline(FakeGenerator(fail_first_responder), scheduler=SlotScheduler(2))
    with pytest.raises(GenerationUnavailable):
        run_job(pipe, spec, units, job_id="job-fail-facts", seed=7, max_workers=2)
    assert calls < len(units)


@pytest.mark.unit
def test_quiz_review_edit_export_contract_and_release_gate(record):
    from tests.generation.conftest import FakeGenerator

    from rag.generation.contracts.errors import ContractError
    from rag.generation.tasks.quiz import review as review_mod

    # 1) multiple_choice with 3 correct + 1 distractor is valid to edit; >5 total options is rejected.
    mc_item = {
        "type": "multiple_choice",
        "stem": "Chọn các tính chất đúng của tam giác cân.",
        "correct_answers": ["Hai cạnh bên bằng nhau", "Hai góc ở đáy bằng nhau", "Đường cao ứng với đáy là trung tuyến"],
        "distractors": [{"text": "Ba cạnh luôn bằng nhau", "reason": "Nhầm với tam giác đều"}],
        "explanation": "Tính chất cơ bản của tam giác cân.",
        "evidence": [{"source_id": "doc-1", "quote": "Tam giác cân...", "source_spans": []}],
    }
    edited_mc = review_mod.validate_edit(
        mc_item,
        {**mc_item, "stem": "Chọn các khẳng định đúng về tam giác cân.", "evidence": []},
    )
    assert edited_mc["evidence"] == mc_item["evidence"]
    with pytest.raises(ContractError, match="edit_invalid_distractors"):
        review_mod.validate_edit(
            mc_item,
            {**mc_item, "distractors": [
                {"text": "Sai 1", "reason": "a"},
                {"text": "Sai 2", "reason": "b"},
                {"text": "Sai 3", "reason": "c"},
            ]},
        )

    # 2) true_false_4 edit preserves per-statement evidence without injecting top-level empty evidence.
    tf_item = {
        "type": "true_false_4",
        "context": "Cho hàm số bậc nhất y = 2x + 1.",
        "statements": [
            {"text": "Hệ số góc bằng 2.", "truth": True, "evidence": [{"source_id": "doc-1", "source_spans": [{"start": 0, "end": 5}]}]},
            {"text": "Đồ thị đi qua (0; 1).", "truth": True, "evidence": [{"source_id": "doc-1", "source_spans": [{"start": 6, "end": 10}]}]},
            {"text": "Hàm số nghịch biến.", "truth": False, "evidence": [{"source_id": "doc-1", "source_spans": [{"start": 11, "end": 15}]}]},
            {"text": "Đồ thị song song trục hoành.", "truth": False, "evidence": [{"source_id": "doc-1", "source_spans": [{"start": 16, "end": 20}]}]},
        ],
        "explanation": "Dựa vào dạng y = ax + b.",
    }
    tf_edit = {
        **tf_item,
        "statements": [{k: v for k, v in s.items() if k != "evidence"} for s in tf_item["statements"]],
    }
    checked_tf = review_mod.validate_edit(tf_item, tf_edit)
    assert "evidence" not in checked_tf
    assert checked_tf["statements"][0]["evidence"] == tf_item["statements"][0]["evidence"]

    # 3) run_job stamps status_at_generation so quiz_report catches audited wrong keys on ACCEPTED drafts,
    #    and export_payload accepts run_job output directly.
    kus = build_knowledge_units(
        [record(PHYS, section_path=("Chương 1", "Bài 2"))],
        count_tokens=tokens,
        max_tokens=400,
    )
    spec = parse_quiz_spec(spec_data(matrix=[{"section": "Bài 2", "type": "single_choice", "level": "biet", "count": 1}]))
    job_res = run_job(GroundedTaskPipeline(FakeGenerator(quiz_responder())), spec, kus, job_id="job-gate", seed=1)
    draft = job_res["drafts"][0]
    assert draft["status"] == review_mod.PASSED
    assert draft["status_at_generation"] == review_mod.PASSED
    accepted = review_mod.review(draft, "accept", reviewer_id="t1")
    exported = review_mod.export_payload(accepted, job=job_res, approved_by="t1")
    assert exported["provenance"]["job_id"] == "job-gate"
    gate = quiz_report([accepted], [{"draft_id": accepted["id"], "key_correct": False}])
    assert gate["wrong_key_passed_unflagged"] == 1
    assert gate["release_gate_ok"] is False


@pytest.mark.unit
def test_sentence_id_v2_quiz_job_all_item_types_and_batched_verify(fake_generator, record):
    from rag.generation.tasks.quiz.items import ITEM_VERSION_V2

    text = (
        "Vận tốc cho biết mức độ nhanh hay chậm của chuyển động. "
        "Công thức tính vận tốc là v = s / t, trong đó s là quãng đường và t là thời gian. "
        "Đơn vị vận tốc thường dùng là m/s và km/h."
    )
    kus = build_knowledge_units(
        [record(text, section_path=("Chương 1", "Bài 2"), record_id="v2")],
        count_tokens=tokens,
        max_tokens=400,
    )

    def v2_responder(task, payload, schema, call):
        if task == "quiz.fact_extract":
            assert "cite" in schema["properties"]["facts"]["items"]["properties"]
            return {
                "facts": [
                    {
                        "statement": "Vận tốc cho biết mức độ nhanh hay chậm của chuyển động.",
                        "kind": "definition",
                        "level_hint": "biet",
                        "cite": ["S1.1"],
                    },
                    {
                        "statement": "Công thức tính vận tốc là v = s / t.",
                        "kind": "procedure",
                        "level_hint": "hieu",
                        "cite": ["S1.2"],
                    },
                    {
                        "statement": "Đơn vị vận tốc thường dùng là m/s và km/h.",
                        "kind": "property",
                        "level_hint": "biet",
                        "cite": ["S1.3"],
                    },
                ]
            }
        if task == "quiz.item.single_choice":
            return {
                "stem": "Đơn vị thường dùng của đại lượng đo mức độ nhanh chậm là gì?",
                "correct_answer": "m/s và km/h",
                "distractors": [
                    {"text": "kg và g", "misconception": "nhầm khối lượng"},
                    {"text": "N và J", "misconception": "nhầm lực và công"},
                    {"text": "m và km", "misconception": "nhầm quãng đường"},
                ],
                "explanation": "Sách giáo khoa nêu đơn vị thường dùng là m/s và km/h.",
                "cite": ["S1.3"],
            }
        if task == "quiz.item.multiple_choice":
            assert "oneOf" not in schema
            return {
                "stem": "Chọn các phát biểu đúng về vận tốc (nhiều đáp án).",
                "correct_answers": [
                    "Công thức tính vận tốc là v = s / t",
                    "Đơn vị thường dùng là m/s và km/h",
                ],
                "distractors": [
                    {"text": "Công thức tính vận tốc là v = s × t", "misconception": "nhân thay vì chia"},
                    {"text": "Đơn vị chuẩn của vận tốc là kg", "misconception": "nhầm đơn vị"},
                ],
                "explanation": "Dựa vào mục công thức và đơn vị vận tốc.",
                "cite": ["S1.2", "S1.3"],
            }
        if task == "quiz.item.true_false_4":
            return {
                "context": "Xét các phát biểu về chuyển động.",
                "statements": [
                    {"text": "Vận tốc cho biết mức độ nhanh hay chậm của chuyển động.", "truth": True, "cite": ["S1.1"]},
                    {"text": "Đơn vị vận tốc thường dùng là m/s và km/h.", "truth": True, "cite": ["S1.3"]},
                    {"text": "Công thức tính vận tốc là v = s × t.", "truth": False, "perturbation": "relation_reverse", "cite": ["S1.2"]},
                    {"text": "Vận tốc không liên quan đến thời gian chuyển động.", "truth": False, "perturbation": "negation", "cite": ["S1.2"]},
                ],
                "explanation": "Kiểm tra khái niệm, đơn vị và công thức.",
            }
        if task == "quiz.item.short_answer":
            return {
                "stem": "Viết công thức tính vận tốc theo quãng đường s và thời gian t.",
                "answer": {"kind": "text", "value": "v = s / t", "accepted": ["v=s/t"]},
                "explanation": "Công thức nêu trong bài là v = s / t.",
                "cite": ["S1.2"],
            }
        if task == "quiz.item.short_essay":
            return {
                "stem": "Giải thích ý nghĩa đại lượng vận tốc trong chuyển động.",
                "rubric": "Giáo viên xem xét học sinh nêu đúng khái niệm nhanh chậm và mối liên hệ quãng đường, thời gian.",
                "model_answer": "Vận tốc đặc trưng cho sự nhanh hay chậm của chuyển động và bằng tỉ số giữa quãng đường đi được với thời gian đi.",
                "cite": ["S1.1"],
            }
        if task == "quiz.verify_item":
            q = payload["question"]
            if q["type"] in ("single_choice", "multiple_choice"):
                return {
                    "key_verdicts": ["entailed" for _ in q["key_options"]],
                    "distractor_verdicts": ["contradicted" for _ in q["distractors"]],
                }
            if q["type"] == "true_false_4":
                return {"statement_verdicts": ["entailed", "entailed", "contradicted", "contradicted"]}
            return {"key_verdict": "entailed"}
        if task == "quiz.solver":
            q = payload["question"]
            if q["type"] == "single_choice":
                return {"choice": next(o["label"] for o in q["options"] if o["text"] == "m/s và km/h")}
            if q["type"] == "multiple_choice":
                return {"choices": [o["label"] for o in q["options"] if "v = s / t" in o["text"] or "km/h" in o["text"]]}
            if q["type"] == "true_false_4":
                return {"answers": [True, True, False, False]}
            return {"answer": "v = s / t"}
        raise AssertionError(task)

    spec = parse_quiz_spec(
        spec_data(
            matrix=[
                {"section": "Bài 2", "type": "single_choice", "level": "biet", "count": 1},
                {"section": "Bài 2", "type": "multiple_choice", "level": "hieu", "count": 1},
                {"section": "Bài 2", "type": "true_false_4", "level": "hieu", "count": 1},
                {"section": "Bài 2", "type": "short_answer", "level": "biet", "count": 1},
                {"section": "Bài 2", "type": "short_essay", "level": "hieu", "count": 1},
            ]
        )
    )
    gen = fake_generator(v2_responder)
    job = run_job(
        GroundedTaskPipeline(gen),
        spec,
        kus,
        job_id="job-v2",
        verify="batched",
        use_sentence_ids=True,
        allow_fact_reuse=True,
    )
    assert job["status_counts"] == {"PASSED": 5}
    assert job["shortages"] == []
    assert all(d["provenance"]["task_version"] == ITEM_VERSION_V2 for d in job["drafts"])
    assert not any(c["task"] == "judge.entailment" for c in gen.calls)
    verify_calls = [c for c in gen.calls if c["task"] == "quiz.verify_item"]
    assert len(verify_calls) == 4  # 4 non-essay items verified in 1 call each
    tf_draft = next(d for d in job["drafts"] if d["type"] == "true_false_4")
    assert all(s["evidence"][0]["source_spans"] for s in tf_draft["item"]["statements"])
    assert registry.get("quiz.verify_item").version == "quiz-verify-1"
    assert registry.get("quiz.fact_extract", "quiz-fact-extract-2").version == "quiz-fact-extract-2"
    assert registry.get("quiz.item.single_choice", ITEM_VERSION_V2).version == ITEM_VERSION_V2


@pytest.mark.unit
def test_batched_verifier_and_solver_unknown_behave_correctly(fake_generator, record):
    kus = units(record)

    def reject_responder(task, payload, schema, call):
        if task == "quiz.verify_item":
            return {"key_verdicts": ["entailed"], "distractor_verdicts": ["entailed", "contradicted", "contradicted"]}
        return quiz_responder()(task, payload, schema, call)

    spec_sc = parse_quiz_spec(spec_data(matrix=[{"section": "Bài 2", "type": "single_choice", "level": "biet", "count": 1}]))
    rejected = run_job(GroundedTaskPipeline(fake_generator(reject_responder)), spec_sc, kus, job_id="j-batch-rej", verify="batched")
    assert rejected["drafts"][0]["status"] == "REJECTED_AUTO"
    assert rejected["drafts"][0]["error_code"] == "distractor_entailed"

    def unknown_tf_responder(task, payload, schema, call):
        if task == "quiz.solver" and payload["question"]["type"] == "true_false_4":
            return {"answers": [True, "unknown", False, False]}
        if task == "quiz.verify_item":
            return {"statement_verdicts": ["entailed", "entailed", "contradicted", "contradicted"]}
        return quiz_responder()(task, payload, schema, call)

    spec_tf = parse_quiz_spec(spec_data(matrix=[{"section": "Bài 2", "type": "true_false_4", "level": "hieu", "count": 1}]))
    flagged = run_job(GroundedTaskPipeline(fake_generator(unknown_tf_responder)), spec_tf, kus, job_id="j-tf-unk", verify="batched")
    assert flagged["drafts"][0]["status"] == "FLAGGED"
    assert "solver_undetermined" in flagged["drafts"][0]["flags"]


@pytest.mark.unit
def test_mcq_van_dung_computation_and_lexical_title_names(fake_generator, record):
    text = (
        "Định luật này nêu rằng mọi vật giữ nguyên trạng thái đứng yên hoặc chuyển động thẳng đều nếu không chịu lực tác dụng. "
        "Một ô tô đi quãng đường 120 km trong 2 giờ."
    )
    kus = build_knowledge_units(
        [record(text, section_path=("Chương 1", "Định luật Newton"), record_id="newton")],
        count_tokens=tokens,
        max_tokens=400,
    )

    def newton_responder(task, payload, schema, call):
        if task == "quiz.fact_extract":
            return {
                "facts": [
                    {
                        "statement": "Định luật Newton nêu rằng vật giữ nguyên trạng thái chuyển động nếu không có lực.",
                        "kind": "property",
                        "level_hint": "van_dung",
                        "quotes": [{"id": "S1", "quote": pick(schema, "Định luật này")}],
                    }
                ]
            }
        if task == "quiz.item.single_choice":
            return {
                "stem": "Một ô tô đi 120 km trong 2 giờ. Vận tốc của ô tô là bao nhiêu?",
                "correct_answer": "60 km/h",
                "computation": "120 / 2",
                "distractors": [
                    {"text": "30 km/h", "misconception": "chia nhầm"},
                    {"text": "240 km/h", "misconception": "nhân nhầm"},
                    {"text": "40 km/h", "misconception": "tính sai"},
                ],
                "explanation": "Ta tính 120 / 2 = 60 km/h.",
                "evidence": [{"id": "S1", "quote": pick(schema, "120 km")}],
            }
        if task == "quiz.verify_item":
            return {"key_verdicts": ["entailed"], "distractor_verdicts": ["contradicted", "contradicted", "contradicted"]}
        if task == "quiz.solver":
            return {"choice": next(o["label"] for o in payload["question"]["options"] if o["text"] == "60 km/h")}
        raise AssertionError(task)

    spec = parse_quiz_spec(
        spec_data(matrix=[{"section": "Định luật Newton", "type": "single_choice", "level": "van_dung", "count": 1}])
    )
    job = run_job(GroundedTaskPipeline(fake_generator(newton_responder)), spec, kus, job_id="j-comp", verify="batched")
    draft = job["drafts"][0]
    assert draft["status"] == "PASSED"
    assert draft["item"]["computation_verified"] is True
    assert "key_number_not_in_source" not in draft["flags"]


@pytest.mark.unit
def test_resolve_topic_units_tiers_checks_and_blueprint_reuse(record):
    from rag.generation.tasks.quiz import checks
    from rag.generation.tasks.quiz.blueprint import fill_blueprint
    from rag.generation.tasks.quiz.knowledge_units import (
        is_exercise_record,
        resolve_topic_units,
    )

    recs = [
        record("Mục lục chương 1 .... 1 .... 2 .... 3 .... 4", section_path=("Mục lục",), record_id="toc"),
        record(
            "Vận tốc đo mức độ nhanh chậm của chuyển động theo công thức v = s / t.",
            section_path=("Chương 1", "Bài 2. Vận tốc"),
            record_id="phys",
        ),
        record(
            "Trong tam giác vuông, bình phương cạnh huyền bằng tổng bình phương hai cạnh góc vuông.",
            section_path=("Chương 2", "Bài 1. Định lý Pythagore"),
            record_id="math",
            offset=200,
        ),
        record(
            "Bài 1. Một người đi 10 km trong 2 giờ, tính vận tốc.",
            section_path=("Chương 1", "IV. Bài tập"),
            record_id="ex",
            offset=400,
        ),
    ]
    kus = build_knowledge_units(recs, count_tokens=tokens, max_tokens=400, is_exercise=is_exercise_record)
    assert [u.exercise for u in kus] == [False, False, False, True]

    # Tier 1 exact, Tier 2 accent-folded heading, Tier 3 BM25, Tier 4 broad fallback
    assert [u.id for u in resolve_topic_units(kus, "Bài 2. Vận tốc")] == [kus[1].id]
    assert [u.id for u in resolve_topic_units(kus, "dinh ly pythagore")] == [kus[2].id]
    assert resolve_topic_units(kus, "quãng đường thời gian mức độ nhanh chậm")[0].id == kus[1].id
    assert [u.id for u in resolve_topic_units(kus, "Ôn tập tổng hợp cuối kỳ")] == [kus[1].id, kus[2].id]

    # Blueprint reuse fills requested count when facts < count
    spec = parse_quiz_spec(
        spec_data(
            matrix=[{"section": "Ôn tập tổng hợp", "type": "single_choice", "level": "biet", "count": 4}]
        )
    )
    facts_by_ku = {
        kus[1].id: [{"id": "f1", "statement": "Công thức vận tốc là v = s / t.", "kind": "definition", "level_hint": "biet"}],
        kus[2].id: [{"id": "f2", "statement": "Định lý Pythagore áp dụng cho tam giác vuông.", "kind": "property", "level_hint": "hieu"}],
    }
    plan = fill_blueprint(
        spec,
        kus,
        facts_by_ku,
        seed=9,
        matched_units_by_row={0: [kus[1], kus[2]]},
        allow_fact_reuse=True,
        focus_topic="vận tốc",
    )
    assert len(plan["slots"]) == 4 and plan["shortages"] == []

    # Checks: negative stem casing + quote contradiction flags
    fixed, neg_flags = checks.fix_negative_stem({"type": "single_choice", "stem": "Phát biểu nào không đúng?"})
    assert "KHÔNG" in fixed["stem"] and neg_flags == ["negative_stem_auto_uppercased"]
    fixed_ex, ex_flags = checks.fix_negative_stem({"type": "single_choice", "stem": "Chọn phương án đúng, ngoại trừ:"})
    assert "NGOẠI TRỪ" in fixed_ex["stem"] and ex_flags == ["negative_stem_auto_uppercased"]

    contradicted_item = {
        "type": "single_choice",
        "stem": "Chất rắn thay đổi ra sao khi nung nóng?",
        "correct_answer": "Chất rắn co lại khi nóng lên.",
        "distractors": [{"text": "Không đổi", "misconception": "sai"}],
        "evidence": [{"quote": "Chất rắn nở ra khi nóng lên."}],
    }
    assert "key_contradicts_evidence" in checks.deterministic_flags(contradicted_item, "Chất rắn nở ra khi nóng lên.")


def _many_units(record, count, *, focus_every=None):
    recs = []
    for i in range(count):
        topic = "quang hợp ở lá cây xanh" if focus_every and i % focus_every == 0 else f"đại lượng số {i}"
        text = (f"Mục {i}. Nội dung bài học nói về {topic}. Khái niệm này được trình bày bằng lời văn "
                f"đầy đủ, có ví dụ minh hoạ và giải thích rõ ràng để học sinh dễ ghi nhớ khi ôn tập cuối kỳ.")
        recs.append(record(text, section_path=("Chương 1", f"Bài {i + 1}"), record_id=f"u-{i}", offset=i * 400))
    kus = build_knowledge_units(recs, count_tokens=tokens, max_tokens=400)
    assert len(kus) == count
    return kus


def _unit_index(payload):
    import json
    import re

    return int(re.search(r"Mục (\d+)\.", json.dumps(payload, ensure_ascii=False)).group(1))


def _lazy_responder(empty_first=0, fact_units=None):
    """One grounded fact per unit; the first ``empty_first`` extractions return nothing."""
    import threading

    lock, seen = threading.Lock(), []

    def respond(task, payload, schema, call):
        if task == "quiz.fact_extract":
            with lock:
                seen.append(_unit_index(payload))
                index = len(seen)
            if fact_units is not None:
                fact_units.append(_unit_index(payload))
            if index <= empty_first:
                return {"facts": []}
            quote = pick(schema, "Nội dung bài học")
            return {"facts": [{"statement": quote, "kind": "definition", "level_hint": "biet",
                               "quotes": [{"id": "S1", "quote": quote}]}]}
        return {}  # item generation is not under test here; drafts are rejected
    return respond


def _extract_calls(generator):
    return [c for c in generator.calls if c["task"] == "quiz.fact_extract"]


@pytest.mark.unit
def test_run_job_extracts_facts_only_for_the_rows_needs(fake_generator, record):
    kus = _many_units(record, 84)
    spec = parse_quiz_spec(spec_data(
        matrix=[{"section": "Chương 1", "type": "single_choice", "level": "biet", "count": 2}]))
    generator = fake_generator(_lazy_responder())
    cache = {}
    job = run_job(GroundedTaskPipeline(generator), spec, kus, job_id="lazy-1", seed=3,
                  fact_cache=cache, max_workers=1, verify="basic")
    # max(2 * 3, 6) = 6 units, not all 84
    assert len(_extract_calls(generator)) == 6
    assert job["fact_extraction"] == {"cached_units": 0, "extracted_units": 6, "rounds": 1}
    assert job["shortages"] == [] and len(job["drafts"]) == 2
    positions = sorted(_unit_index(c["payload"]) for c in _extract_calls(generator))
    assert positions[0] < 20 and positions[-1] > 60, positions   # spread over the document

    # A second job prefers cached units and makes no new extraction call.
    again = fake_generator(_lazy_responder())
    job2 = run_job(GroundedTaskPipeline(again), spec, kus, job_id="lazy-2", seed=3,
                   fact_cache=cache, max_workers=1, verify="basic")
    assert _extract_calls(again) == [] and job2["fact_extraction"]["cached_units"] == 6
    assert job2["shortages"] == []


@pytest.mark.unit
@pytest.mark.parametrize("workers", [1, 4])
def test_run_job_extracts_another_batch_when_the_first_has_too_few_facts(fake_generator, record, workers):
    from rag.generation.runtime.scheduler import SlotScheduler

    kus = _many_units(record, 84)
    spec = parse_quiz_spec(spec_data(
        matrix=[{"section": "Chương 1", "type": "single_choice", "level": "biet", "count": 3}]))
    # first batch: max(3 * 3, 6) = 9 units, of which only 1 yields a fact
    generator = fake_generator(_lazy_responder(empty_first=8))
    job = run_job(GroundedTaskPipeline(generator, scheduler=SlotScheduler(workers)), spec, kus,
                  job_id="lazy-3", seed=5, max_workers=workers, verify="basic")
    calls = _extract_calls(generator)
    assert len(calls) == 18 and len({_unit_index(c["payload"]) for c in calls}) == 18
    assert job["fact_extraction"]["rounds"] == 2 and job["shortages"] == []

    # A section with too few units still reports the shortage after exhausting them.
    small = kus[:4]
    short = fake_generator(_lazy_responder(empty_first=100))
    job_short = run_job(GroundedTaskPipeline(short), spec, small, job_id="lazy-4", seed=5,
                        max_workers=1, verify="basic")
    assert len(_extract_calls(short)) == 4
    assert job_short["shortages"][0]["filled"] == 0


@pytest.mark.unit
def test_run_job_focus_topic_ranks_units_and_reaches_item_prompt(fake_generator, record):
    kus = _many_units(record, 40, focus_every=7)
    focus_ids = {i for i, u in enumerate(kus) if "quang hợp" in u.text}
    spec = parse_quiz_spec(spec_data(
        focus_topic="  Quang hợp\n ở lá  ",
        matrix=[{"section": "Chương 1", "type": "single_choice", "level": "biet", "count": 2}]))
    assert spec.focus_topic == "Quang hợp ở lá"
    order = []
    generator = fake_generator(_lazy_responder(fact_units=order))
    run_job(GroundedTaskPipeline(generator), spec, kus, job_id="lazy-5", seed=1, max_workers=1, verify="basic")
    assert set(order[:len(focus_ids)]) == focus_ids
    item_calls = [c for c in generator.calls if c["task"].startswith("quiz.item")]
    assert item_calls and all(c["payload"].get("focus_topic") == "Quang hợp ở lá" for c in item_calls)


@pytest.mark.unit
def test_quiz_spec_focus_topic_validation():
    assert parse_quiz_spec(spec_data()).focus_topic is None
    assert parse_quiz_spec(spec_data(focus_topic="   ")).focus_topic is None
    for bad in (5, ["x"], "a" * 301):
        with pytest.raises(ValueError):
            parse_quiz_spec(spec_data(focus_topic=bad))


def exercise_responder(*, computation="24 / 2", copy_numbers=False, calls=None):
    """Exercise template + a numeric variant whose key is checked by safe_math."""
    def respond(task, payload, schema, call):
        if calls is not None:
            calls.append(call)
        if task == "quiz.exercise_extract":
            assert "Bài 1." in str(payload["evidence"])
            return {"exercises": [{"statement": "Một người đi xe đạp 15 km trong 1 giờ. Tính vận tốc.",
                                   "method": "v = s / t",
                                   "quotes": [{"id": "S1", "quote": pick(schema, "15 km")}]}]}
        if task == "quiz.item.short_answer":
            assert payload["facts"][0]["kind"] == "exercise" and payload["facts"][0]["method"] == "v = s / t"
            distance, hours = ("15", "1") if copy_numbers else ("24", "2")
            value = "15" if copy_numbers else "12"
            return {"stem": f"Một bạn đạp xe được {distance} km trong {hours} giờ. Vận tốc của bạn là bao nhiêu km/h?",
                    "answer": {"kind": "number", "value": value, "unit": "km/h", "tolerance": 0,
                               "computation": f"{distance} / {hours}" if computation else ""},
                    "explanation": "Áp dụng v = s / t.",
                    "evidence": [{"id": "S1", "quote": pick(schema, "15 km")}]}
        if task == "quiz.solver":
            assert call["system"].startswith("You are a careful student") and "new problem" in call["system"]
            return {"answer": "15 km/h" if copy_numbers else "12 km/h"}
        raise AssertionError(task)
    return respond


def exercise_spec(item_type="short_answer", **row):
    return parse_quiz_spec(spec_data(content="exercise", matrix=[
        {"section": "Bài 2", "type": item_type, "level": "van_dung", "count": 1, "source": "exercise", **row}]))


@pytest.mark.unit
def test_exercise_row_builds_a_verified_variant_from_the_books_exercise(fake_generator, record):
    calls = []
    generator = fake_generator(exercise_responder(calls=calls))
    job = run_job(GroundedTaskPipeline(generator), exercise_spec(), units(record), job_id="ex-1", seed=2)
    assert job["shortages"] == [] and job["status_counts"] == {"FLAGGED": 1}
    draft = job["drafts"][0]
    item = draft["item"]
    assert draft["source"] == "exercise" and item["source"] == "exercise"
    assert item["answer"]["value_number"] == 12 and item["answer"]["computation_verified"] is True
    assert draft["flags"] == ["exercise_variant"]
    tasks = [c["task"] for c in calls]
    # the lesson unit is not extracted for an exercise row, the exercise unit is; no entailment judge
    assert tasks.count("quiz.exercise_extract") == 1 and "quiz.fact_extract" not in tasks
    assert "judge.entailment" not in tasks and tasks.count("quiz.solver") == 1
    item_call = next(c for c in calls if c["task"] == "quiz.item.short_answer")
    assert "new practice problem" in item_call["system"]


@pytest.mark.unit
def test_exercise_variant_needs_a_computation_and_flags_copied_numbers(fake_generator, record):
    unverified = run_job(GroundedTaskPipeline(fake_generator(exercise_responder(computation=""))),
                         exercise_spec(), units(record), job_id="ex-2", seed=2, verify="basic")
    assert unverified["drafts"][0]["status"] == "REJECTED_AUTO"
    assert unverified["drafts"][0]["error_code"] == "exercise_variant_unverified"
    copied = run_job(GroundedTaskPipeline(fake_generator(exercise_responder(copy_numbers=True))),
                     exercise_spec(), units(record), job_id="ex-3", seed=2)
    assert copied["drafts"][0]["flags"] == ["exercise_numbers_unchanged", "exercise_variant"]


@pytest.mark.unit
def test_exercise_spec_validation_and_proposal(record):
    from rag.generation.tasks.quiz.blueprint import propose_matrix
    from rag.generation.tasks.quiz.knowledge_units import (
        exercise_owner_label,
        resolve_exercise_units,
    )

    with pytest.raises(ValueError, match="matrix_source_type"):
        exercise_spec("true_false_4")
    with pytest.raises(ValueError, match="matrix_source"):
        exercise_spec(source="worksheet")
    with pytest.raises(ValueError, match="content"):
        parse_quiz_spec(spec_data(content="everything"))
    spec = exercise_spec()
    assert spec.uses_exercises and spec.matrix[0].source == "exercise"
    assert not parse_quiz_spec(spec_data()).uses_exercises

    kus = build_knowledge_units(
        [record(PHYS, section_path=("Chương 1", "Bài 2. Vận tốc"), record_id="a"),
         record(EXERCISE, section_path=("Chương 1", "Bài 2. Vận tốc", "Bài tập"), record_id="b", offset=500)],
        count_tokens=tokens, max_tokens=400, is_exercise=lambda r: r["text"].startswith("Bài 1."))
    lesson, exercise = kus
    assert exercise_owner_label(exercise) == "Bài 2. Vận tốc"
    assert resolve_exercise_units(kus, "Bài 2. Vận tốc") == [exercise]
    assert resolve_exercise_units(kus, "bai 2. van toc") == [exercise]
    assert resolve_exercise_units(kus, "Chương 9") == []
    facts = {lesson.id: [{"id": "f1", "level_hint": "biet"}],
             exercise.id: [{"id": "x1", "level_hint": "van_dung"}, {"id": "x2", "level_hint": "van_dung"}]}
    rows = propose_matrix(kus, facts, total=3, item_types=("true_false_4",), source="exercise")
    assert [(r.section, r.type, r.level, r.count, r.source) for r in rows] == [
        ("Bài 2. Vận tốc", "short_answer", "van_dung", 2, "exercise")]
    theory = propose_matrix(kus, facts, total=3)
    assert [(r.section, r.source) for r in theory] == [("Bài 2. Vận tốc", "theory")]


@pytest.mark.unit
def test_registry_registers_exercise_extract_tasks():
    names = {s["name"] for s in registry.catalog()}
    assert "quiz.exercise_extract" in names
    assert registry.get("quiz.exercise_extract").version == "quiz-exercise-extract-1"
    assert registry.get("quiz.exercise_extract", "quiz-exercise-extract-2").version == "quiz-exercise-extract-2"


@pytest.mark.unit
def test_explanations_false_omits_explanation_and_allows_edit(fake_generator, record):
    kus = units(record)
    ev = [kus[0].evidence()]
    with_expl = item_schema({"type": "single_choice", "level": "biet", "explanations": True}, ev)
    without_expl = item_schema({"type": "single_choice", "level": "biet", "explanations": False}, ev)
    assert "explanation" in with_expl["required"] and "explanation" in with_expl["properties"]
    assert "explanation" not in without_expl["required"] and "explanation" not in without_expl["properties"]

    seen_systems = []

    def no_expl_responder(task, payload, schema, call):
        if task.startswith("quiz.item."):
            seen_systems.append((task, call["system"], schema))
            assert "explanation" not in schema.get("properties", {})
            assert "explanation" not in schema.get("required", [])
            assert "explanation:" not in call["system"]
            base = quiz_responder()(task, payload, schema, call)
            base.pop("explanation", None)
            return base
        return quiz_responder()(task, payload, schema, call)

    spec = parse_quiz_spec(spec_data(options={"explanations": False}))
    job = run_job(GroundedTaskPipeline(fake_generator(no_expl_responder)), spec, kus, job_id="no-expl", verify="basic")
    assert job["status_counts"] == {"PASSED": 3}
    assert len(seen_systems) == 3
    assert all(d["item"]["explanation"] == "" for d in job["drafts"])
    assert all(layout["explanation"] == "" for layout in job["layouts"])

    sc_draft = next(d for d in job["drafts"] if d["type"] == "single_choice")
    sc_edited = {k: v for k, v in sc_draft["item"].items() if k != "explanation"}
    sc_edited["correct_answer"] = "m/s"
    res_sc = review.review(sc_draft, "edit", reviewer_id="t1", edited_item=sc_edited)
    assert res_sc["status"] == "EDITED_ACCEPTED" and res_sc["item"]["explanation"] == ""

    tf_draft = next(d for d in job["drafts"] if d["type"] == "true_false_4")
    tf_edited = {k: v for k, v in tf_draft["item"].items() if k != "explanation"}
    tf_edited["context"] = "Xét chuyển động của một xe máy."
    res_tf = review.review(tf_draft, "edit", reviewer_id="t1", edited_item=tf_edited)
    assert res_tf["status"] == "EDITED_ACCEPTED" and res_tf["item"]["explanation"] == ""


@pytest.mark.unit
def test_parallel_forms_proposes_fills_and_runs_disjoint_forms(fake_generator, record):
    from rag.generation.tasks.quiz.blueprint import propose_matrix

    with pytest.raises(ValueError, match="too_many_items"):
        parse_quiz_spec(
            spec_data(
                options={"parallel_forms": 2},
                matrix=[{"section": "Bài 2", "type": "single_choice", "level": "biet", "count": 51}],
            )
        )

    kus = units(record)
    facts_by_ku = {
        kus[0].id: [
            {"id": "f1", "level_hint": "biet"},
            {"id": "f2", "level_hint": "biet"},
            {"id": "f3", "level_hint": "biet"},
            {"id": "f4", "level_hint": "hieu"},
        ]
    }
    proposed = propose_matrix(kus, facts_by_ku, total=3, forms=2)
    # "hieu" has only 1 fact (< 2), so it is excluded; "biet" has 3 // 2 = 1 form-item capacity.
    assert [(r.level, r.count) for r in proposed] == [("biet", 1)]

    spec = parse_quiz_spec(
        spec_data(
            options={"parallel_forms": 2},
            matrix=[{"section": "Bài 2", "type": "single_choice", "level": "biet", "count": 1}],
        )
    )
    job = run_job(GroundedTaskPipeline(fake_generator(quiz_responder())), spec, kus, job_id="pf-1", verify="basic")
    assert job["shortages"] == []
    assert len(job["drafts"]) == 2
    assert {d["form_index"] for d in job["drafts"]} == {1, 2}
    assert job["drafts"][0]["fact_ids"] != job["drafts"][1]["fact_ids"]


@pytest.mark.unit
def test_accepted_draft_reedit_preserves_original_item(fake_generator, record):
    kus = units(record)
    spec = parse_quiz_spec(
        spec_data(matrix=[{"section": "Bài 2", "type": "single_choice", "level": "biet", "count": 1}])
    )
    job = run_job(GroundedTaskPipeline(fake_generator(quiz_responder())), spec, kus, job_id="reedit-1", verify="basic")
    draft = job["drafts"][0]
    original = dict(draft["item"])

    accepted = review.review(draft, "accept", reviewer_id="t1")
    assert accepted["status"] == review.ACCEPTED

    first_edit_item = {**original, "stem": "Câu hỏi đã sửa lần 1?"}
    edited_once = review.review(accepted, "edit", reviewer_id="t1", edited_item=first_edit_item)
    assert edited_once["status"] == review.EDITED_ACCEPTED
    assert edited_once["original_item"]["stem"] == original["stem"]

    second_edit_item = {**original, "stem": "Câu hỏi đã sửa lần 2?"}
    edited_twice = review.review(edited_once, "edit", reviewer_id="t1", edited_item=second_edit_item)
    assert edited_twice["status"] == review.EDITED_ACCEPTED
    assert edited_twice["item"]["stem"] == "Câu hỏi đã sửa lần 2?"
    assert edited_twice["original_item"]["stem"] == original["stem"]


@pytest.mark.unit
def test_allow_fact_reuse_and_regenerate_instruction_and_cancel(fake_generator, record):
    import threading

    from rag.generation.pipeline import GenerationCancelled

    kus = units(record)
    spec = parse_quiz_spec(
        spec_data(
            options={"allow_fact_reuse": True},
            matrix=[{"section": "Bài 2", "type": "single_choice", "level": "biet", "count": 4}],
        )
    )
    gen = fake_generator(quiz_responder())
    pipeline = GroundedTaskPipeline(gen)
    job = run_job(pipeline, spec, kus, job_id="reuse-1", verify="basic")
    assert job["shortages"] == []
    assert len(job["drafts"]) == 4

    flagged = review.review(job["drafts"][0], "regenerate", reviewer_id="t1")
    regenerated = regenerate(
        pipeline,
        spec,
        flagged,
        kus[0],
        [{"id": "f0", "statement": "Đơn vị vận tốc thường dùng là m/s và km/h.", "kind": "property", "quote_ids": ["S1"]}],
        verify="basic",
        instruction="Đổi sang câu hỏi về đơn vị m/s",
    )
    assert regenerated["regenerations"] == 1
    item_calls = [c for c in gen.calls if c["task"] == "quiz.item.single_choice"]
    assert item_calls[-1]["payload"]["revision_instruction"] == "Đổi sang câu hỏi về đơn vị m/s"
    assert "revision_instruction" in item_calls[-1]["system"]

    stop = threading.Event()
    stop.set()
    with pytest.raises(GenerationCancelled):
        run_job(pipeline, spec, kus, job_id="cancel-1", verify="basic", cancelled=stop)


@pytest.mark.unit
def test_export_payload_preserves_quote_and_statement_labels(fake_generator, record):
    kus = units(record)
    spec = parse_quiz_spec(
        spec_data(
            matrix=[
                {"section": "Bài 2", "type": "single_choice", "level": "biet", "count": 1},
                {"section": "Bài 2", "type": "true_false_4", "level": "hieu", "count": 1},
            ]
        )
    )
    job = run_job(GroundedTaskPipeline(fake_generator(quiz_responder())), spec, kus, job_id="exp-quote-1", verify="basic")

    sc_draft = review.review(next(d for d in job["drafts"] if d["type"] == "single_choice"), "accept", reviewer_id="t1")
    sc_export = review.export_payload(sc_draft, job=job, approved_by="t1")
    assert sc_export["sources"][0]["source_id"] == "doc-v1"
    assert "Đơn vị vận tốc" in sc_export["sources"][0]["quote"]

    tf_draft = review.review(next(d for d in job["drafts"] if d["type"] == "true_false_4"), "accept", reviewer_id="t1")
    tf_export = review.export_payload(tf_draft, job=job, approved_by="t1")
    assert [s["statement_label"] for s in tf_export["sources"]] == ["a", "b", "c", "d"]
    assert all(isinstance(s["quote"], str) and s["quote"] for s in tf_export["sources"])


@pytest.mark.unit
def test_self_containment_prefix_cleanup_and_external_ref_detection():
    from rag.generation.tasks.quiz import checks

    cleaned = checks.clean_document_reference_prefix(
        {"type": "single_choice", "stem": "Theo tài liệu, vận tốc là đại lượng đặc trưng cho sự nhanh chậm của chuyển động?"}
    )
    assert cleaned["stem"] == "Vận tốc là đại lượng đặc trưng cho sự nhanh chậm của chuyển động?"

    cleaned_math = checks.clean_document_reference_prefix(
        {"type": "single_choice", "stem": "Theo nội dung đã học, $v = s / t$ là công thức gì?"}
    )
    assert cleaned_math["stem"] == "$v = s / t$ là công thức gì?"

    assert checks.text_external_reference_issue("Đa thức đặc trưng trong [S1.1] là gì?") == "raw_citation_tag"
    assert checks.text_external_reference_issue("Dựa vào hình ảnh bên dưới, tính gia tốc của vật.") == "missing_visual_reference"
    assert checks.text_external_reference_issue("Quan sát Hình 2.1 để tìm giá trị cực đại.") == "missing_visual_reference"
    assert checks.text_external_reference_issue("Theo đồ thị bên, vật chuyển động như thế nào?") == "missing_visual_reference"
    assert checks.text_external_reference_issue("Theo tài liệu, phương trình (1.1.1) có nghiệm là gì?") == "unresolved_equation_number"
    assert checks.text_external_reference_issue("Hệ (1.2.2) thuộc loại phương trình vi phân nào?") == "unresolved_equation_number"
    assert checks.text_external_reference_issue("Theo Định lý 4.1.1, điều kiện (3.1.4) có nghiệm duy nhất.") == "unresolved_equation_number"
    assert checks.text_external_reference_issue("Bảng từ vựng dưới đây (trang 29) nêu nghĩa của từ nào?") == "missing_document_context"
    assert checks.text_external_reference_issue("Theo đoạn thông tin, mô hình này có vai trò gì?") == "missing_document_context"
    assert checks.text_external_reference_issue("Nội dung nào thuộc phạm vi Chương 2 của giáo trình?") == "missing_document_context"
    assert checks.text_external_reference_issue("Trích trong Mục 4.4 cho biết điều gì?") == "unresolved_equation_number"

    # Normal self-contained exam questions must NOT be flagged.
    assert checks.text_external_reference_issue("Tính diện tích hình vuông có cạnh bằng 5 cm.") is None
    assert checks.text_external_reference_issue("Trong bảng tuần hoàn các nguyên tố hóa học, natri thuộc chu kì nào?") is None
    assert checks.text_external_reference_issue("Cho phương trình bậc hai $x^2 - 5x + 6 = 0$. Tổng hai nghiệm bằng bao nhiêu?") is None
    assert checks.text_external_reference_issue("Một vật khối lượng m = 0,5 kg gắn vào lò xo có độ cứng k = 20 N/m.") is None
    assert checks.text_external_reference_issue("Bảng dưới đây cho số liệu:\n| x | y |\n|---|---|\n| 1 | 2 |") is None


@pytest.mark.unit
def test_non_self_contained_item_triggers_retry_hint_and_facts_filter(fake_generator, record):
    from rag.generation.tasks.quiz import facts as quiz_facts
    from rag.generation.tasks.quiz.job import generate_item

    rec = record(
        "Hệ (1.2.2) là hệ phương trình vi phân tuyến tính. "
        "Hình 2.1 minh họa đường đi. "
        "Vận tốc trung bình bằng quãng đường chia cho thời gian.",
        section_path=("Chương 1", "Bài 2"),
    )
    kus = build_knowledge_units([rec], count_tokens=lambda s: max(1, len(s) // 4))
    unit = kus[0]

    def fact_responder(task, payload, schema, call):
        if task == "quiz.fact_extract":
            return {
                "facts": [
                    {
                        "statement": "Hệ (1.2.2) là hệ tuyến tính.",
                        "kind": "definition",
                        "level_hint": "biet",
                        "quotes": [{"id": "S1", "quote": pick(schema, "Hệ (1.2.2)")}],
                    },
                    {
                        "statement": "Vận tốc trung bình bằng quãng đường chia thời gian.",
                        "kind": "definition",
                        "level_hint": "biet",
                        "quotes": [{"id": "S1", "quote": pick(schema, "Vận tốc trung bình")}],
                    },
                ]
            }
        raise AssertionError(task)

    extracted = quiz_facts.extract_facts(GroundedTaskPipeline(fake_generator(fact_responder)), unit)
    assert len(extracted["facts"]) == 1
    assert "Vận tốc trung bình" in extracted["facts"][0]["statement"]

    seen_systems = []

    def retry_item_responder(task, payload, schema, call):
        if task == "quiz.item.single_choice":
            seen_systems.append(call["system"])
            good_quote = {"id": "S1", "quote": pick(schema, "Vận tốc trung bình")}
            if len(seen_systems) == 1:
                return {
                    "stem": "Dựa vào hình ảnh Hình 2.1 trong [S1.1], vận tốc tính thế nào?",
                    "correct_answer": "Quãng đường chia thời gian",
                    "distractors": [
                        {"text": "Quãng đường nhân thời gian", "misconception": "Nhầm phép nhân"},
                        {"text": "Thời gian chia quãng đường", "misconception": "Đảo phân số"},
                        {"text": "Quãng đường cộng thời gian", "misconception": "Nhầm phép cộng"},
                    ],
                    "explanation": "Vận tốc trung bình bằng quãng đường chia thời gian.",
                    "evidence": [good_quote],
                }
            return {
                "stem": "Theo tài liệu, vận tốc trung bình của một chuyển động được tính bằng công thức nào?",
                "correct_answer": "Quãng đường chia thời gian",
                "distractors": [
                    {"text": "Quãng đường nhân thời gian", "misconception": "Nhầm phép nhân"},
                    {"text": "Thời gian chia quãng đường", "misconception": "Đảo phân số"},
                    {"text": "Quãng đường cộng thời gian", "misconception": "Nhầm phép cộng"},
                ],
                "explanation": "Vận tốc trung bình bằng quãng đường chia thời gian.",
                "evidence": [good_quote],
            }
        raise AssertionError(task)

    spec = parse_quiz_spec(spec_data(matrix=[{"section": "Bài 2", "type": "single_choice", "level": "biet", "count": 1}]))
    slot = {
        "slot_id": "r0-0",
        "row_index": 0,
        "type": "single_choice",
        "level": "biet",
        "fact_ids": [extracted["facts"][0]["id"]],
        "seed": 42,
    }
    draft = generate_item(
        GroundedTaskPipeline(fake_generator(retry_item_responder)),
        spec,
        slot,
        unit,
        extracted["facts"],
        job_id="retry-1",
        verify="basic",
    )
    assert len(seen_systems) == 2
    assert "RETRY FEEDBACK:" in seen_systems[1]
    assert draft["status"] == review.PASSED
    assert draft["item"]["stem"] == "Vận tốc trung bình của một chuyển động được tính bằng công thức nào?"
