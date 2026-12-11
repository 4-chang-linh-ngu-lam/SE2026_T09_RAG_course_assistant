import json

from services.rag.citations.answerability import PremiseAwareAnswerabilityVerifier
from services.rag.generation.rag_answer import validate_reasoned_synthesis
from services.rag.pipeline import RagPipeline
from services.rag.retrieval.conversation_state import (
    ConversationStateManager,
    ConversationStateQueryWriter,
)
from services.rag.search.retrieval_plan import SearchRequest, should_use_context_hint


def _evidence(text, source_id="doc:1", evidence_id="S1"):
    return [{
        "id": evidence_id,
        "text": text,
        "record": {
            "source_id": source_id,
            "text": text,
            "source_spans": [{"start": 0, "end": len(text), "source_start": 0, "source_end": len(text)}],
        },
    }]


class _StaticGenerator:
    def __init__(self, payload):
        self.payload = payload
        self.calls = 0

    def generate(self, messages, schema):
        self.calls += 1
        return {"finish_reason": "stop", "text": json.dumps(self.payload, ensure_ascii=False)}


def test_premise_aware_verifier_rejects_inverse_relation_even_if_answerable_true():
    evidence = _evidence("Roosevelt chi phối nền chính trị Mỹ trong suốt 12 năm.")
    answer = {
        "status": "answered",
        "claims": [{"text": "Roosevelt chi phối nền chính trị Mỹ.", "evidence": [{"id": "S1"}]}],
    }
    gen = _StaticGenerator({
        "decisions": [{
            "claim_id": "C1",
            "subject_match": True,
            "relation_direction_match": False,
            "premise_and_scope_match": True,
            "answerable": True,
        }],
    })
    res = PremiseAwareAnswerabilityVerifier(gen).verify(
        "Roosevelt bị tác động như thế nào từ nền chính trị Mỹ?", answer, evidence,
    )
    assert res["state"] == "completed"
    assert res["claims"] == []
    assert res["all_filtered"] is True
    assert res["decisions"][0]["answerable"] is False


def test_premise_aware_verifier_accepts_when_all_three_checks_hold():
    evidence = _evidence("Đảng Dân chủ đã thắng cử tổng thống năm 2009.")
    answer = {
        "status": "answered",
        "claims": [{"text": "Đảng Dân chủ", "evidence": [{"id": "S1"}]}],
    }
    gen = _StaticGenerator({
        "decisions": [{
            "claim_id": "C1",
            "subject_match": True,
            "relation_direction_match": True,
            "premise_and_scope_match": True,
            "answerable": True,
        }],
    })
    res = PremiseAwareAnswerabilityVerifier(gen).verify(
        "Đảng nào thắng cử tổng thống năm 2009?", answer, evidence,
    )
    assert res["state"] == "completed"
    assert len(res["claims"]) == 1
    assert res["all_filtered"] is False


def test_conversation_state_preserves_topic_on_abstention_and_passes_focus_sources():
    class Counter:
        identity = {"unit": "tokens", "name": "test", "version": "1"}

        def count(self, text):
            return len(text.split())

    class FocusCapturingRetriever:
        counter = Counter()
        identity = {"version": "focus-test-retriever"}
        children = {
            "c1": {"source_id": "doc-labor", "retrieval_eligible": True},
            "c2": {"source_id": "doc-other", "retrieval_eligible": True},
        }

        def __init__(self):
            self.focus_history = []

        def retrieve(self, request, *, authorize):
            authorize()
            self.focus_history.append(set(request.focus_source_ids))
            text = "Người lao động theo hợp đồng không xác định thời hạn thuộc đối tượng tham gia."
            item = {
                "id": "c1",
                "source_id": "doc-labor",
                "section_path": ["Bảo hiểm xã hội"],
                "text": text,
                "source_spans": [{"start": 0, "end": len(text), "source_start": 0, "source_end": len(text)}],
            }
            return {
                "status": "retrieved_unverified",
                "ranked_child_ids": ["c1"],
                "context": {"items": [item], "skipped_budget_child_ids": [], "context": text},
                "flags": [],
                "trace": {"total_ms": 1.0, "query_embeddings_computed": 1, "passes": []},
            }

    class TurnGenerator:
        counter = Counter()
        identity = {"version": "focus-test-gen"}
        context_tokens = 4096
        max_new_tokens = 128

        def __init__(self):
            self.turn = 0

        def count_messages(self, messages):
            return sum(self.counter.count(m["content"]) for m in messages)

        def generate(self, messages, schema):
            self.turn += 1
            if self.turn == 1:
                return {"finish_reason": "stop", "text": json.dumps({
                    "answer_form": "factoid", "status": "answered",
                    "claims": [{"text": "Người lao động", "evidence": [{"id": "S1"}]}],
                }, ensure_ascii=False)}
            if self.turn == 2:
                return {"finish_reason": "stop", "text": json.dumps({
                    "answer_form": "explanation", "status": "insufficient_evidence", "claims": [],
                }, ensure_ascii=False)}
            return {"finish_reason": "stop", "text": json.dumps({
                "answer_form": "explanation", "status": "answered",
                "claims": [{"text": "Người lao động theo hợp đồng không xác định thời hạn", "evidence": [{"id": "S1"}]}],
            }, ensure_ascii=False)}

    retriever = FocusCapturingRetriever()
    pipeline = RagPipeline(retriever, generator=TurnGenerator(), answer_policy="adaptive_answer")
    state = ConversationStateManager()

    r1 = pipeline.answer(SearchRequest("Ai tham gia bảo hiểm xã hội?"), authorize=lambda: {"c1", "c2"}, conversation_state=state)
    assert r1["status"] == "answered"
    assert state.snapshot().retrieved_source_ids[0] == "doc-labor"

    # Turn 2 abstains: state must preserve prior topic entities & active source focus
    r2 = pipeline.answer(SearchRequest("Chi tiết ngoài tài liệu?"), authorize=lambda: {"c1", "c2"}, conversation_state=state)
    assert r2["status"] == "insufficient_evidence"
    assert "doc-labor" in state.snapshot().retrieved_source_ids
    assert state.snapshot().entities

    # Turn 3 implicit follow-up receives focus_source_ids={"doc-labor"}
    r3 = pipeline.answer(SearchRequest("Còn ai nữa?"), authorize=lambda: {"c1", "c2"}, conversation_state=state)
    assert r3["status"] == "answered"
    assert "doc-labor" in retriever.focus_history[-1]

    # Turn 4 revokes doc-labor -> fail-closed: state cleared, focus_source_ids must be empty!
    r4 = pipeline.answer(SearchRequest("Còn ai nữa?"), authorize=lambda: {"c2"}, conversation_state=state)
    assert r4["trace"]["conversation_state"]["invalidated_previous_state"] is True
    assert retriever.focus_history[-1] == set()


def test_implicit_vietnamese_followups_trigger_context_hint():
    hint = "Thực thể chính: Bảo hiểm xã hội\nCâu hỏi trước: Ai phải đóng bảo hiểm?"
    for query in (
        "Còn 85% trường hợp thì sao?",
        "Còn ai nữa?",
        "Cách tiếp cận này làm như thế nào?",
        "Bạn làm nhiệm vụ gì?",
        "những người khác trong tổ chức nào?",
    ):
        assert should_use_context_hint(query, hint) is True


def test_reasoned_synthesis_accepts_compatible_bridge_types_and_preserves_concise_answer():
    ev = [
        *_evidence("Harold Godwinson is buried at Waltham Abbey.", source_id="doc:1", evidence_id="S1"),
        *_evidence("Waltham Abbey is a market town in Essex.", source_id="doc:2", evidence_id="S2"),
    ]
    raw = {
        "finish_reason": "stop",
        "text": json.dumps({
            "status": "answered",
            "facts": [
                {
                    "subject": "Harold Godwinson", "subject_type": "person",
                    "relation": "buried at", "object": "Waltham Abbey", "object_type": "abbey",
                    "quote": "Harold Godwinson is buried at Waltham Abbey.",
                    "quote_source_id": "S1", "evidence": [{"id": "S1"}], "depends_on": None,
                },
                {
                    "subject": "Waltham Abbey", "subject_type": "town",
                    "relation": "located in", "object": "Essex", "object_type": "county",
                    "quote": "Waltham Abbey is a market town in Essex.",
                    "quote_source_id": "S2", "evidence": [{"id": "S2"}], "depends_on": 0,
                },
            ],
            "answer_fact_indices": [1],
            "operation": "bridge_relation",
            "answer": "Essex",
            "evidence": [{"id": "S1"}, {"id": "S2"}],
        }),
    }
    answer, _trace = validate_reasoned_synthesis(
        raw, ev, query="In which county is the English king Harold Godwinson buried?",
    )
    assert answer["status"] == "answered"
    assert answer["answer"] == "Essex [S1] [S2]"


def test_adaptive_answer_not_hijacked_by_source_bound_multipart():
    class Counter:
        identity = {"unit": "tokens", "name": "test", "version": "1"}

        def count(self, text):
            return len(text.split())

    class SingleRetriever:
        counter = Counter()
        identity = {"version": "multipart-guard-test"}
        children = {"c1": {"source_id": "doc:1", "retrieval_eligible": True}}

        def retrieve(self, request, *, authorize):
            authorize()
            text = (
                "Owsley Stanley was an American audio engineer and clandestine chemist. "
                "He was a key figure in the San Francisco Bay Area hippie movement during the 1960s. "
                "He recorded the album Old and in the Way."
            )
            item = {
                "id": "c1", "source_id": "doc:1", "section_path": ["Owsley Stanley"], "text": text,
                "source_spans": [{"start": 0, "end": len(text), "source_start": 0, "source_end": len(text)}],
            }
            return {
                "status": "retrieved_unverified", "ranked_child_ids": ["c1"],
                "context": {"items": [item], "skipped_budget_child_ids": [], "context": text},
                "flags": [], "trace": {"total_ms": 1.0, "query_embeddings_computed": 1, "passes": []},
            }

    class SynthGenerator:
        counter = Counter()
        identity = {"version": "synth-test-gen"}
        context_tokens = 4096
        max_new_tokens = 256

        def count_messages(self, messages):
            return sum(self.counter.count(m["content"]) for m in messages)

        def generate(self, messages, schema):
            if "facts" in schema.get("properties", {}):
                return {"finish_reason": "stop", "text": json.dumps({
                    "status": "answered",
                    "facts": [{
                        "subject": "Old and in the Way", "subject_type": "album",
                        "relation": "recorded by", "object": "Owsley Stanley", "object_type": "person",
                        "quote": "Owsley Stanley was an American audio engineer",
                        "quote_source_id": "S1", "evidence": [{"id": "S1"}], "depends_on": None,
                    }],
                    "answer_fact_indices": [0],
                    "operation": "lookup",
                    "answer": "Owsley Stanley",
                    "evidence": [{"id": "S1"}],
                })}
            return {"finish_reason": "stop", "text": json.dumps({
                "answer_form": "factoid", "status": "answered",
                "claims": [{"text": "Owsley Stanley", "evidence": [{"id": "S1"}]}],
            })}

    pipeline = RagPipeline(SingleRetriever(), generator=SynthGenerator(), answer_policy="adaptive_answer")
    res = pipeline.answer(
        SearchRequest(
            "Which American audio engineer and clandestine chemist, who was a key figure "
            "in the San Francisco Bay Area hippie movement during the 1960s recorded the album Old and in the Way?"
        ),
        authorize=lambda: {"c1"},
    )
    assert res["status"] == "answered"
    assert res["trace"]["answer_strategy"] != "reasoning:source_bound_multipart"
    assert "Owsley Stanley" in res["answer"]


def test_step_by_step_tutor_policy_supports_four_grounded_guiding_steps():
    class Counter:
        identity = {"unit": "tokens", "name": "test", "version": "1"}

        def count(self, text):
            return len(text.split())

    class MathRetriever:
        counter = Counter()
        identity = {"version": "math-test"}
        children = {"c1": {"source_id": "math:ch2", "retrieval_eligible": True}}

        def retrieve(self, request, *, authorize):
            authorize()
            text = "Phương trình bậc hai ax^2 + bx + c = 0 (a != 0) có biệt thức Delta = b^2 - 4ac."
            item = {
                "id": "c1", "source_id": "math:ch2", "section_path": ["Chương 2", "Phương trình bậc hai"],
                "text": text,
                "source_spans": [{"start": 0, "end": len(text), "source_start": 0, "source_end": len(text)}],
            }
            return {
                "status": "retrieved_unverified", "ranked_child_ids": ["c1"],
                "context": {"items": [item], "skipped_budget_child_ids": [], "context": text},
                "flags": [], "trace": {"total_ms": 1.0, "query_embeddings_computed": 1, "passes": []},
            }

    class TutorGenerator:
        counter = Counter()
        identity = {"version": "tutor-test-gen"}
        context_tokens = 4096
        max_new_tokens = 256

        def count_messages(self, messages):
            return sum(self.counter.count(m["content"]) for m in messages)

        def generate(self, messages, schema):
            assert "step-by-step tutor for grades 6-12" in messages[0]["content"]
            assert schema["properties"]["claims"]["maxItems"] == 4
            return {"finish_reason": "stop", "text": json.dumps({
                "status": "answered",
                "claims": [
                    {"text": "Bước 1: Xác định các hệ số a, b, c của phương trình bậc hai (a != 0).", "evidence": [{"id": "S1"}]},
                    {"text": "Bước 2: Áp dụng công thức tính biệt thức Delta = b^2 - 4ac.", "evidence": [{"id": "S1"}]},
                    {"text": "Bước 3: Thay hệ số cụ thể vào công thức để tìm giá trị Delta.", "evidence": [{"id": "S1"}]},
                    {"text": "Gợi mở: Em hãy thử tính Delta trước rồi so sánh với 0 nhé.", "evidence": [{"id": "S1"}]},
                ],
            }, ensure_ascii=False)}

    pipeline = RagPipeline(MathRetriever(), generator=TutorGenerator(), answer_policy="step_by_step")
    res = pipeline.answer(
        SearchRequest("Hướng dẫn em cách so sánh và tính biệt thức Delta của phương trình bậc hai?"),
        authorize=lambda: {"c1"},
    )
    assert res["status"] == "answered"
    assert len(res["claims"]) == 4
    assert res["trace"]["answer_policy"] == "step_by_step"
    assert res["citation_location_verified"] is True


def test_truncated_synthesis_skips_doomed_repair_and_falls_back_immediately():
    class Counter:
        identity = {"unit": "tokens", "name": "test", "version": "1"}

        def count(self, text):
            return len(text.split())

    class SimpleRetriever:
        counter = Counter()
        identity = {"version": "trunc-test"}
        children = {"c1": {"source_id": "doc:1", "retrieval_eligible": True}}

        def retrieve(self, request, *, authorize):
            authorize()
            text = "Alpha is larger than Beta."
            item = {
                "id": "c1", "source_id": "doc:1", "section_path": ["Compare"], "text": text,
                "source_spans": [{"start": 0, "end": len(text), "source_start": 0, "source_end": len(text)}],
            }
            return {
                "status": "retrieved_unverified", "ranked_child_ids": ["c1"],
                "context": {"items": [item], "skipped_budget_child_ids": [], "context": text},
                "flags": [], "trace": {"total_ms": 1.0, "query_embeddings_computed": 1, "passes": []},
            }

    class TruncatingGenerator:
        counter = Counter()
        identity = {"version": "trunc-gen"}
        context_tokens = 4096
        max_new_tokens = 256

        def __init__(self):
            self.calls = 0

        def count_messages(self, messages):
            return sum(self.counter.count(m["content"]) for m in messages)

        def generate(self, messages, schema):
            self.calls += 1
            if "facts" in schema.get("properties", {}):
                return {"finish_reason": "length", "text": '{"status": "answered", "facts": [{"subject": "Alpha"'}
            return {"finish_reason": "stop", "text": json.dumps({
                "status": "answered",
                "claims": [{"text": "Alpha", "evidence": [{"id": "S1"}]}],
            })}

    gen = TruncatingGenerator()
    pipeline = RagPipeline(SimpleRetriever(), generator=gen, answer_policy="adaptive_answer")
    res = pipeline.answer(SearchRequest("Compare Alpha and Beta: which is larger?"), authorize=lambda: {"c1"})
    assert res["status"] == "answered"
    assert res["answer"] == "Alpha [S1]"
    assert res["trace"]["answer_strategy"] == "generator:direct_answer_synthesis_fallback"
    # Must be 2 calls (1 truncated synthesis + 1 direct fallback), NOT 3 (no wasted repair call!)
    assert gen.calls == 2

