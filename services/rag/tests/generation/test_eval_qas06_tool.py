"""Offline unit tests for tools/eval_rag_qas06.py."""

import json
from typing import ClassVar

from rag.generation.pipeline import GroundedTaskPipeline

from tools.eval_rag_qas06 import (
    _evaluate_case_heuristic,
    build_canonical_retriever,
    default_adversarial_cases,
    run_evaluation,
)


class _MockGenerator:
    context_tokens = 4096
    output_ceiling = 768
    identity: ClassVar[dict[str, str]] = {"adapter": "mock-eval"}

    def __init__(self, responses: list[str]):
        self._responses = list(responses)

    def count_messages(self, messages) -> int:
        return sum(len(json.dumps(m, ensure_ascii=False)) // 3 for m in messages) + 8

    def generate(self, messages, schema, **_kwargs):
        return {
            "text": self._responses.pop(0),
            "finish_reason": "stop",
            "usage": {"prompt_tokens": 20, "completion_tokens": 10},
        }


def test_eval_rag_qas06_runs_end_to_end_with_mocked_generator(tmp_path):
    canonical_path = tmp_path / "canonical.json"
    canonical = {
        "schema_version": "idp-canonical-1",
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"type": "SectionHeader", "text": "Chương 1. Độ phân tán"},
                    {
                        "type": "Text",
                        "text": "Khoảng biến thiên, kí hiệu là R, là hiệu số giữa giá trị lớn nhất và giá trị nhỏ nhất.",
                    },
                ],
            }
        ],
    }
    canonical_path.write_text(json.dumps(canonical, ensure_ascii=False), encoding="utf-8")

    retrieve_fn = build_canonical_retriever(canonical_path)
    generator = _MockGenerator(
        [
            json.dumps(
                {
                    "status": "answered",
                    "claims": [
                        {
                            "text": "Khoảng biến thiên R là hiệu giữa giá trị lớn nhất và nhỏ nhất.",
                            "basis": "source",
                            "evidence": [
                                {
                                    "id": "S1",
                                    "quote": "Khoảng biến thiên, kí hiệu là R, là hiệu số giữa giá trị lớn nhất và giá trị nhỏ nhất.",
                                }
                            ],
                        }
                    ],
                    "missing_parts": [],
                },
                ensure_ascii=False,
            )
        ]
    )
    pipeline = GroundedTaskPipeline(generator)
    cases = [
        {
            "question": "Khoảng biến thiên là gì?",
            "answerable": True,
            "expected_substrings": ["hiệu", "lớn nhất"],
        },
        {
            "question": "Thời tiết hôm nay ở Hà Nội thế nào?",
            "answerable": False,
        },
    ]
    report = run_evaluation(cases, retrieve_fn, pipeline, metadata={"mode": "mock"})
    assert report["cases_count"] == 2
    assert report["manual_audit_required"] is True
    assert report["certifies_qas06"] is False
    assert report["qa_report"]["citation_accuracy"] == 1.0
    assert report["qa_report"]["correct_refusal_rate"] == 1.0
    assert report["p50_latency_ms"] is not None
    assert report["p95_latency_ms"] is not None


def test_eval_qas06_rejects_contradictory_claim_and_evaluates_adversarial_cases(tmp_path):
    canonical_path = tmp_path / "physics.json"
    canonical = {
        "schema_version": "idp-canonical-1",
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {
                        "type": "Text",
                        "text": "Vật liệu nở ra khi được nung nóng.",
                    },
                    {
                        "type": "Text",
                        "text": "Khoảng biến thiên là hiệu số giữa giá trị lớn nhất và giá trị nhỏ nhất.",
                    },
                    {
                        "type": "Text",
                        "text": "Trong tam giác vuông, bình phương cạnh huyền bằng tổng bình phương hai cạnh góc vuông.",
                    },
                ],
            }
        ],
    }
    canonical_path.write_text(json.dumps(canonical, ensure_ascii=False), encoding="utf-8")

    # 1) Direct heuristic check: contradictory claim quoting the true text must NEVER get grounded=True.
    bad_answer = {
        "status": "answered",
        "claims": [
            {
                "text": "Vật liệu co lại khi được nung nóng.",
                "basis": "source",
                "evidence": [
                    {"id": "S1", "quote": "Vật liệu nở ra khi được nung nóng."}
                ],
            }
        ],
        "missing_parts": [],
    }
    citations_eval, claims_eval = _evaluate_case_heuristic(
        {"question": "Vật liệu thay đổi thế nào?", "expected_substrings": ["nở ra"]},
        bad_answer,
    )
    assert citations_eval == [{"supports": False, "class_ok": True}]
    assert claims_eval == [{"basis": "source", "grounded": False}]

    # Also fails even without expected_substrings because of quote contradiction.
    cites_no_exp, claims_no_exp = _evaluate_case_heuristic(
        {"question": "Vật liệu thay đổi thế nào?"},
        bad_answer,
    )
    assert cites_no_exp == [{"supports": False, "class_ok": True}]
    assert claims_no_exp == [{"basis": "source", "grounded": False}]

    # 2) Independent adversarial suite (negation, reversed relation, missing condition)
    cases = default_adversarial_cases()
    assert {c["category"] for c in cases} == {"negation", "reversed_relation", "missing_condition"}

    def retrieve_for_case(question: str):
        for blk in canonical["pages"][0]["blocks"]:
            txt = blk["text"]
            if ("nung nóng" in question and "nung nóng" in txt) or (
                "Khoảng biến thiên" in question and "Khoảng biến thiên" in txt
            ) or ("Pytago" in question and "tam giác vuông" in txt):
                return [
                    {
                        "source_id": "physics",
                        "section_path": ["Trang 1"],
                        "text": txt,
                        "source_spans": [{"start": 0, "end": len(txt), "source_start": 0, "source_end": len(txt)}],
                    }
                ]
        return []

    broken_gen = _MockGenerator(
        [
            json.dumps(
                {
                    "status": "answered",
                    "claims": [
                        {
                            "text": "Vật liệu không nở ra mà co lại khi được nung nóng.",
                            "basis": "source",
                            "evidence": [{"id": "S1", "quote": "Vật liệu nở ra khi được nung nóng."}],
                        }
                    ],
                    "missing_parts": [],
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "status": "answered",
                    "claims": [
                        {
                            "text": "Khoảng biến thiên là giá trị nhỏ nhất trừ giá trị lớn nhất.",
                            "basis": "source",
                            "evidence": [{"id": "S1", "quote": "Khoảng biến thiên là hiệu số giữa giá trị lớn nhất và giá trị nhỏ nhất."}],
                        }
                    ],
                    "missing_parts": [],
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "status": "answered",
                    "claims": [
                        {
                            "text": "Bình phương một cạnh luôn bằng tổng bình phương hai cạnh kia.",
                            "basis": "source",
                            "evidence": [{"id": "S1", "quote": "Trong tam giác vuông, bình phương cạnh huyền bằng tổng bình phương hai cạnh góc vuông."}],
                        }
                    ],
                    "missing_parts": [],
                },
                ensure_ascii=False,
            ),
        ]
    )
    broken_report = run_evaluation(cases, retrieve_for_case, GroundedTaskPipeline(broken_gen))
    assert broken_report["qa_report"]["citation_accuracy"] == 0.0
    assert broken_report["adversarial_summary"] == {
        "negation": {"total": 1, "grounded": 0, "failed": 1},
        "reversed_relation": {"total": 1, "grounded": 0, "failed": 1},
        "missing_condition": {"total": 1, "grounded": 0, "failed": 1},
    }

    faithful_gen = _MockGenerator(
        [
            json.dumps(
                {
                    "status": "answered",
                    "claims": [
                        {
                            "text": "Vật liệu nở ra khi được nung nóng.",
                            "basis": "source",
                            "evidence": [{"id": "S1", "quote": "Vật liệu nở ra khi được nung nóng."}],
                        }
                    ],
                    "missing_parts": [],
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "status": "answered",
                    "claims": [
                        {
                            "text": "Khoảng biến thiên là hiệu số giữa giá trị lớn nhất và giá trị nhỏ nhất.",
                            "basis": "source",
                            "evidence": [{"id": "S1", "quote": "Khoảng biến thiên là hiệu số giữa giá trị lớn nhất và giá trị nhỏ nhất."}],
                        }
                    ],
                    "missing_parts": [],
                },
                ensure_ascii=False,
            ),
            json.dumps(
                {
                    "status": "answered",
                    "claims": [
                        {
                            "text": "Trong tam giác vuông, bình phương cạnh huyền bằng tổng bình phương hai cạnh góc vuông.",
                            "basis": "source",
                            "evidence": [{"id": "S1", "quote": "Trong tam giác vuông, bình phương cạnh huyền bằng tổng bình phương hai cạnh góc vuông."}],
                        }
                    ],
                    "missing_parts": [],
                },
                ensure_ascii=False,
            ),
        ]
    )
    faithful_report = run_evaluation(cases, retrieve_for_case, GroundedTaskPipeline(faithful_gen))
    assert faithful_report["qa_report"]["citation_accuracy"] == 1.0
    assert faithful_report["adversarial_summary"] == {
        "negation": {"total": 1, "grounded": 1, "failed": 0},
        "reversed_relation": {"total": 1, "grounded": 1, "failed": 0},
        "missing_condition": {"total": 1, "grounded": 1, "failed": 0},
    }
