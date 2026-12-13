"""Phase 1 remediation regression tests for RAG generation, quotes, critic, provenance, and HTTP slot backoff."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

SERVICES_ROOT = Path(__file__).resolve().parents[2]
if str(SERVICES_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICES_ROOT))

import httpx
import pytest

from rag.citations.source_quotes import (
    _math_spans,
    _window_slices,
    sentence_unit_enums,
)
from rag.generation.contracts.citations import sentence_id_index
from rag.generation.contracts.errors import ContractError
from rag.generation.contracts.evidence import evidence_items
from rag.generation.openai_compatible import OpenAICompatibleGenerator
from rag.generation.pipeline import GroundedTaskPipeline
from rag.generation.runtime.scheduler import SlotScheduler
from rag.generation.tasks.qa.quick import QUICK, answer_quick
from rag.generation.tasks.quiz.blueprint import parse_quiz_spec
from rag.generation.tasks.quiz.checks import find_latex_syntax_issues
from rag.generation.tasks.quiz.exam_critic import evaluate_exam
from rag.generation.tasks.quiz.items import build_schema_v2, validate, validate_v2
from rag.generation.tasks.quiz.job import run_job
from rag.generation.tasks.quiz.knowledge_units import build_knowledge_units


def test_latex_check_allows_snake_case_and_backtick_code_while_keeping_math_strict():
    assert find_latex_syntax_issues([
        "Biến `user_id` và `max_val` dùng để lưu khóa chính `a_1` trong Python.",
        "Hàm def compute_total(max_val, a_b_c): return user_id.",
    ]) == []
    for bad in ("Tính x^2 + 1.", "Số hạng a_n.", "Giá trị 1/2^1.", "Lũy thừa 10^{-3}.", "Dãy a_{n+1}."):
        assert "math_outside_delimiters" in find_latex_syntax_issues([bad]), bad


def test_computation_rejects_trivial_constant_and_stem_disconnected_expressions(record):
    ev = evidence_items([record("Vận tốc v = s / t; ô tô đi 24 km trong 2 giờ có vận tốc 12 km/h.")])
    task_sa_ex = {"type": "short_answer", "source": "exercise"}
    quote = "ô tô đi 24 km trong 2 giờ có vận tốc 12 km/h."

    with pytest.raises(ContractError, match="computation_trivial"):
        validate(
            {
                "stem": "Một xe đi 24 km trong 2 giờ. Tính vận tốc.",
                "answer": {"kind": "number", "value": "12", "unit": "km/h", "tolerance": 0, "computation": "12"},
                "explanation": "v = s / t.",
                "evidence": [{"id": "S1", "quote": quote}],
            },
            task_sa_ex,
            ev,
        )

    with pytest.raises(ContractError, match="computation_disconnected_from_stem"):
        validate(
            {
                "stem": "Một xe đi 24 km trong 2 giờ. Tính vận tốc.",
                "answer": {"kind": "number", "value": "12", "unit": "km/h", "tolerance": 0, "computation": "5 + 7"},
                "explanation": "v = s / t.",
                "evidence": [{"id": "S1", "quote": quote}],
            },
            task_sa_ex,
            ev,
        )

    ok = validate(
        {
            "stem": "Một xe đi 24 km trong 2 giờ. Tính vận tốc.",
            "answer": {"kind": "number", "value": "12", "unit": "km/h", "tolerance": 0, "computation": "24 / 2"},
            "explanation": "v = 24 / 2 = 12 km/h.",
            "evidence": [{"id": "S1", "quote": quote}],
        },
        task_sa_ex,
        ev,
    )
    assert ok["answer"]["computation_verified"] is True


def test_source_quotes_preserve_math_spans_and_long_v2_formulas(record):
    long_sentence = (
        "Ở đây là phần giới thiệu rất dài nhằm đẩy biểu thức toán học vượt qua ngưỡng một trăm sáu mươi ký tự "
        "cộng thêm vài chữ nữa để kiểm tra $a + b + c + d = e$ ngay cuối câu này."
    )
    spans = _math_spans(long_sentence)
    assert spans
    ma, mb = spans[0]
    for wa, wb in _window_slices(long_sentence, 0, len(long_sentence), math_spans=spans):
        assert not (wa < ma < wb < mb) and not (ma < wa < mb < wb)

    long_formula = "$" + " + ".join(f"x_{i}" for i in range(1, 36)) + " = S$"
    assert 170 < len(long_formula) < 512
    ev = evidence_items([record(f"Công thức tổng quát:\n{long_formula}")])
    enums = sentence_unit_enums(ev)
    assert any(long_formula in unit for unit in enums["S1"])
    _, id_map = sentence_id_index(ev, enums)
    target_sid = next(sid for sid, (_eid, q) in id_map.items() if long_formula in q)
    schema = build_schema_v2(
        {"type": "single_choice", "level": "biet", "explanations": True, "facts": [{"statement": "x", "kind": "definition"}]},
        ev,
    )
    assert target_sid in schema["properties"]["cite"]["items"]["enum"]
    validated = validate_v2(
        {
            "stem": "Tổng dãy ký hiệu $x_i$ bằng bao nhiêu?",
            "correct_answer": "$S$",
            "distractors": [
                {"text": "$0$", "misconception": "sai"},
                {"text": "$1$", "misconception": "sai"},
                {"text": "$2S$", "misconception": "sai"},
            ],
            "explanation": "Theo công thức tổng quát.",
            "cite": [target_sid],
        },
        {"type": "single_choice", "level": "biet", "explanations": True},
        ev,
    )
    assert long_formula in validated["evidence"][0]["quote"]


def test_exam_critic_detects_intra_section_multiple_leaks_and_isolates_forms(fake_generator, record):
    spec = parse_quiz_spec(
        {
            "class_id": "c1",
            "purpose": "ASSESSMENT_DRAFT",
            "grade": 12,
            "subject": "Hóa học",
            "scope": [{"document_version_id": "doc-v1", "section_paths": [["Chương 1"]]}],
            "matrix": [
                {"section": "Este", "section_key": "PART_1", "type": "single_choice", "level": "biet", "count": 3, "points": 0.25},
            ],
        }
    )
    drafts = [
        {
            "slot_id": "s1",
            "section_key": "PART_1",
            "form_index": 1,
            "type": "single_choice",
            "level": "biet",
            "points": 0.25,
            "fact_ids": ["f1"],
            "status": "PASSED",
            "flags": [],
            "item": {
                "type": "single_choice",
                "stem": "Chất nào sau đây có mùi thơm hoa quả?",
                "correct_answer": "Etyl axetat CH3COOC2H5",
                "distractors": [{"text": "A"}, {"text": "B"}, {"text": "C"}],
            },
        },
        {
            "slot_id": "s2",
            "section_key": "PART_1",
            "form_index": 1,
            "type": "single_choice",
            "level": "biet",
            "points": 0.25,
            "fact_ids": ["f2"],
            "status": "PASSED",
            "flags": [],
            "item": {
                "type": "single_choice",
                "stem": "Biết etyl axetat ch3cooc2h5 tan ít trong nước, phản ứng thủy phân là gì?",
                "correct_answer": "Phản ứng este hóa nghịch",
                "distractors": [{"text": "A"}, {"text": "B"}, {"text": "C"}],
            },
        },
        {
            "slot_id": "s3",
            "section_key": "PART_1",
            "form_index": 1,
            "type": "single_choice",
            "level": "biet",
            "points": 0.25,
            "fact_ids": ["f3"],
            "status": "PASSED",
            "flags": [],
            "item": {
                "type": "single_choice",
                "stem": "Phản ứng với NaOH của etyl axetat ch3cooc2h5 tạo muối gì?",
                "correct_answer": "CH3COONa",
                "distractors": [{"text": "A"}, {"text": "B"}, {"text": "C"}],
            },
        },
        {
            "slot_id": "s4-f2",
            "section_key": "PART_2",
            "form_index": 2,
            "type": "single_choice",
            "level": "biet",
            "points": 0.25,
            "fact_ids": ["f1"],
            "status": "PASSED",
            "flags": [],
            "item": {
                "type": "single_choice",
                "stem": "Trong đề 2, etyl axetat ch3cooc2h5 có công thức thu gọn là gì?",
                "correct_answer": "C4H8O2",
                "distractors": [{"text": "A"}, {"text": "B"}, {"text": "C"}],
            },
        },
    ]
    critic = evaluate_exam(drafts, spec, [])
    flags = critic["flags_by_slot"]
    assert "possible_answer_leakage" in flags.get("s2", [])
    assert "possible_answer_leakage" in flags.get("s3", [])
    assert "s4-f2" not in flags

    txt = (
        "Este etyl axetat là chất lỏng không màu mùi thơm dịu tan ít trong nước. "
        "Phản ứng thủy phân este trong môi trường kiềm gọi là phản ứng xà phòng hóa. "
        "Axit axetic tác dụng với etanol khi có axit sunfuric đặc làm xúc tác tạo thành este."
    )
    kus = build_knowledge_units([record(txt, section_path=("Chương 1", "Este"), record_id="ku1")],
                                count_tokens=lambda t: len(t) // 4 + 1, max_tokens=400)
    form_spec = parse_quiz_spec(
        {
            "class_id": "c1",
            "purpose": "PRACTICE",
            "grade": 12,
            "subject": "Hóa học",
            "scope": [{"document_version_id": "doc-v1", "section_paths": [["Chương 1"]]}],
            "matrix": [{"section": "Este", "type": "single_choice", "level": "biet", "count": 1}],
            "options": {"parallel_forms": 2, "allow_fact_reuse": True},
        }
    )

    def responder(task, payload, schema, _call):
        quotes = []
        def walk(o):
            if isinstance(o, dict):
                if "enum" in o and o.get("maxLength") == 160:
                    quotes.extend(o["enum"])
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)
        walk(schema)
        q = quotes[0] if quotes else txt[:40]
        if task == "quiz.fact_extract":
            return {
                "facts": [
                    {"statement": "Este etyl axetat có mùi thơm dịu.", "kind": "property", "level_hint": "biet", "quotes": [{"id": "S1", "quote": q}]},
                    {"statement": "Xà phòng hóa là thủy phân este trong kiềm.", "kind": "definition", "level_hint": "biet", "quotes": [{"id": "S1", "quote": q}]},
                ]
            }
        idx = payload.get("facts", [{}])[0].get("statement", "")
        return {
            "stem": f"Phát biểu nào đúng về {idx[:20]}?",
            "correct_answer": "Mùi thơm dịu",
            "distractors": [
                {"text": "Chất khí", "misconception": "sai"},
                {"text": "Tan vô hạn", "misconception": "sai"},
                {"text": "Kim loại", "misconception": "sai"},
            ],
            "explanation": "Theo tính chất vật lý.",
            "evidence": [{"id": "S1", "quote": q}],
        }

    job = run_job(GroundedTaskPipeline(fake_generator(responder)), form_spec, kus, job_id="forms-1", verify="basic")
    assert {lay["form_index"] for lay in job["layouts"]} == {1, 2}
    assert set(job["exam_critic"]["forms"]) == {"1", "2"}


def test_dependent_judge_provenance_and_openai_slot_release_on_429(fake_generator, record):
    ev = evidence_items([record("Quang hợp là quá trình cây xanh tổng hợp chất hữu cơ từ ánh sáng.", record_id="S1")])

    def qa_responder(task, _payload, _schema, _call):
        if task == "qa.quick":
            return {
                "status": "answered",
                "missing_parts": [],
                "claims": [{
                    "text": "Cây xanh tổng hợp chất hữu cơ nhờ ánh sáng.",
                    "basis": "source",
                    "evidence": [{"id": "S1", "quote": "Quang hợp là quá trình cây xanh tổng hợp chất hữu cơ từ ánh sáng."}],
                }],
            }
        if task == "judge.entailment":
            return {"verdict": "entailed"}
        if task == "judge.claims_batch":
            return {"verdicts": [{"verdict": "entailed"}]}
        raise AssertionError(task)

    out = answer_quick(GroundedTaskPipeline(fake_generator(qa_responder)), question="Quang hợp là gì?", evidence=ev, judge=True)
    assert out["status"] == "answered"
    assert len(out["provenance"]) == 1
    assert out["provenance"][0]["task"] == "qa.quick"
    assert [c["task"] for c in out["provenance"][0]["dependent_calls"]] == ["judge.entailment"]

    gen = OpenAICompatibleGenerator("https://api.example.com", "sk-test", context_tokens=4096, max_new_tokens=512, output_ceiling=768)
    assert getattr(gen._http_client, "trust_env", None) is False
    gen._http_client.close()

    call_log: list[tuple[str, float]] = []
    lock = threading.Lock()
    attempts = {"slow": 0}
    slow_hit_429 = threading.Event()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        user_msg = body["messages"][-1]["content"]
        with lock:
            if "SLOW_429" in user_msg:
                attempts["slow"] += 1
                call_log.append(("slow_try", time.monotonic()))
                if attempts["slow"] == 1:
                    slow_hit_429.set()
                    return httpx.Response(429, headers={"Retry-After": "0.35"})
                return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": '{"status": "insufficient_evidence", "claims": [], "missing_parts": []}'}}]})
            call_log.append(("fast_done", time.monotonic()))
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": '{"status": "insufficient_evidence", "claims": [], "missing_parts": []}'}}]})

    gen._http_client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        pipe = GroundedTaskPipeline(gen, scheduler=SlotScheduler(1))
        slow_res = []
        fast_res = []
        t1 = threading.Thread(target=lambda: slow_res.append(pipe.run(QUICK, {"question": "SLOW_429?", "config": None}, ev)))
        t2 = threading.Thread(target=lambda: (slow_hit_429.wait(timeout=3), fast_res.append(pipe.run(QUICK, {"question": "FAST_REQ?", "config": None}, ev))))
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)
        assert slow_res[0].ok and fast_res[0].ok
        order = [tag for tag, _ in call_log]
        assert order == ["slow_try", "fast_done", "slow_try"]
    finally:
        gen.close()
