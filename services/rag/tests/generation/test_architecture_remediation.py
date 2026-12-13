"""Regression tests for architecture remediation in services/rag."""

from __future__ import annotations

from pathlib import Path
import sys

import pytest

SERVICES_ROOT = Path(__file__).resolve().parents[3]
if str(SERVICES_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICES_ROOT))

from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.generation.contracts.evidence import evidence_items
from rag.generation.pipeline import GroundedTaskPipeline
from rag.generation.policy.config import TutorConfig
from rag.generation.runtime.deadline import DeadlineExceeded
from rag.generation.runtime.scheduler import SchedulerBusy
from rag.generation.tasks.qa.quick import answer_quick
from rag.generation.tasks.qa.render import REFUSAL_NOTICE, render_answer
from rag.generation.tasks.qa.step import StepSession, check_step_v2
from rag.idp.canonical.projection import (
    canonical_to_markdown,
    locate_spans_in_canonical,
    locate_spans_in_page_ranges,
)
from rag.retrieval.corpus import load_retriever
from rag.retrieval.retrieval import RetrievalConfig
from rag.search.retrieval_plan import SearchRequest


def test_locate_spans_in_page_ranges_matches_canonical_locator():
    artifact = {
        "schema_version": "idp-canonical-1",
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"block_id": "b1", "type": "SectionHeader", "text": "Chương 1"},
                    {"block_id": "b2", "type": "Text", "text": "Định nghĩa đạo hàm cơ bản."},
                ],
            },
            {
                "page_number": 2,
                "blocks": [
                    {"block_id": "b3", "type": "SectionHeader", "text": "Bài 2"},
                    {"block_id": "b4", "type": "Text", "text": "Quy tắc tính đạo hàm của hàm hợp."},
                ],
            },
        ],
    }
    text, page_ranges = canonical_to_markdown(artifact)
    idx = text.index("Quy tắc tính")
    spans = [(idx, idx + 15)]
    assert locate_spans_in_page_ranges(page_ranges, spans, "PDF", include_block=True) == locate_spans_in_canonical(
        artifact, spans, "PDF", include_block=True
    )


def test_single_claim_v2_judge_receives_neighbor_sentence_window(fake_generator, record):
    ev = evidence_items(
        [
            record(
                "Xét phương trình bậc hai chuẩn. Định thức delta bằng b^2 - 4ac. Nếu delta > 0 phương trình có hai nghiệm phân biệt.",
                record_id="r1",
            )
        ]
    )
    seen_judge_evidence: list[list[str]] = []

    def responder(task, payload, _schema, _call):
        if task == "qa.quick":
            return {
                "status": "answered",
                "claims": [
                    {
                        "text": "Định thức delta bằng b^2 - 4ac nên có hai nghiệm phân biệt khi delta > 0.",
                        "basis": "source",
                        "cite": ["S1.2"],
                    }
                ],
                "missing_parts": [],
            }
        if task == "judge.entailment":
            seen_judge_evidence.append([e["text"] for e in payload["evidence"]])
            return {"verdict": "entailed"}
        raise AssertionError(f"unexpected task {task}")

    ans = answer_quick(
        GroundedTaskPipeline(fake_generator(responder)),
        question="Khi nào phương trình bậc hai có hai nghiệm?",
        evidence=ev,
        judge=True,
        use_sentence_ids=True,
    )
    assert ans["status"] == "answered"
    assert len(seen_judge_evidence) == 1
    assert "Định thức delta bằng b^2 - 4ac." in seen_judge_evidence[0]
    assert "Nếu delta > 0 phương trình có hai nghiệm phân biệt." in seen_judge_evidence[0]


@pytest.mark.parametrize("error_cls", [DeadlineExceeded, SchedulerBusy])
def test_confirm_correct_availability_error_does_not_increment_streak(fake_generator, error_cls):
    base_gen = fake_generator(lambda *_a: {"verdict": "correct", "reply": "Tốt lắm!"})

    class UnavailableConfirmPipeline(GroundedTaskPipeline):
        def run(self, spec, task_input, evidence=(), **kwargs):
            if spec.name == "qa.step_check":
                raise error_cls()
            return super().run(spec, task_input, evidence, **kwargs)

    session = StepSession(
        plan={
            "version": "qa-step-plan-2.vi2",
            "status": "planned",
            "problem": "Giải x + 1 = 3",
            "final_answer": "x = 2",
            "steps": [{"goal": "Tìm x", "expected": "hai", "evidence": [], "hints": ["Gợi ý 1"]}],
            "_ai_recent_turns": [],
        },
        config=TutorConfig(allow_general_knowledge=True, allow_solution_reveal=False).to_dict(),
    )
    assert session.public_view()["allow_solution_reveal"] is False

    pipe = UnavailableConfirmPipeline(base_gen)
    ev1 = check_step_v2(pipe, session, "chuyển vế rồi rút gọn ra hai")
    ev2 = check_step_v2(pipe, session, "chuyển vế rồi rút gọn lại ra hai")
    assert ev1["kind"] == "step_unconfirmed"
    assert ev2["kind"] == "step_unconfirmed"
    assert session.plan.get("_ai_unconfirmed_streak", 0) == 0


def test_render_safety_blocked_refusal_notice():
    rendered = render_answer(
        {
            "status": "insufficient_evidence",
            "refusal_reason": "safety_blocked",
            "claims": [],
            "missing_parts": [],
        },
        lambda *_a: None,
    )
    assert rendered["notice"] == REFUSAL_NOTICE["safety_blocked"]
    assert rendered["refusal_reason"] == "safety_blocked"


def test_text_retriever_accepts_and_validates_soft_deadline_override(tmp_path):
    class _Counter:
        identity = {"kind": "test-word", "unit": "tokens", "version": 1}

        def count(self, text: str) -> int:
            return len(text.split())

    class _Enc:
        counter = _Counter()
        identity = {
            "adapter": "idp-bge-m3-onnx-dense-1",
            "model": "BAAI/bge-m3",
            "model_sha256": "a" * 64,
            "tokenizer_sha256": "b" * 64,
            "dimension": 4,
            "pooling": "cls_l2",
            "max_input_tokens": 128,
            "query_prefix": "",
            "passage_prefix": "",
            "intra_threads": 2,
            "inter_threads": 1,
            "providers": ["CPUExecutionProvider"],
            "onnxruntime": "1.20.0",
            "tokenizers": "0.21.0",
            "cpu_mem_arena": False,
            "memory_pattern": False,
        }

        def canary_vector(self) -> list[float]:
            return [1.0, 0.0, 0.0, 0.0]

        def encode(self, texts, **_kwargs):
            import numpy as np

            return np.tile(np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32), (len(texts), 1)), {}

    enc = _Enc()
    corpus_dir = tmp_path / "corpus"
    build_corpus([TextDocument("doc-1", "Đạo hàm của x bình phương là 2x.")], corpus_dir, encoder=enc, max_tokens=128)
    cfg = RetrievalConfig(arms=("dense", "lexical"), soft_deadline_ms=5000, decompose_comparisons=False)
    retriever, _, _ = load_retriever(corpus_dir, encoder=enc, config=cfg)

    res = retriever.retrieve(
        SearchRequest(query="đạo hàm"),
        authorize=lambda: set(retriever.children),
        soft_deadline_ms=250.0,
    )
    assert res["context"]["items"]

    for bad in (0, -10.0, True, float("inf")):
        with pytest.raises(ValueError, match="soft_deadline_ms"):
            retriever.retrieve(
                SearchRequest(query="đạo hàm"),
                authorize=lambda: set(retriever.children),
                soft_deadline_ms=bad,
            )
