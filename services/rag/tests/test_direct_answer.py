import json

import pytest

from services.rag.generation.answer_contract import coupled_answer_schema
from services.rag.generation.rag_answer import (
    ADAPTIVE_ANSWER_SYSTEM,
    ADAPTIVE_ANSWER_VERSION,
    DIRECT_ANSWER_SYSTEM,
    DIRECT_ANSWER_VERSION,
    answer_schema,
    messages_for,
    validate_answer,
)
from services.rag.generation.extractive_reader import (
    EXTRACTIVE_ANSWER_VERSION,
    EXTRACTIVE_FALLBACK_ANSWER_VERSION,
    validate_extractive_answer,
)
from services.rag.pipeline import (
    ADAPTIVE_ANSWER_RAG_VERSION,
    DIRECT_ANSWER_RAG_VERSION,
    EXTRACTIVE_FALLBACK_RAG_VERSION,
    EXTRACTIVE_RAG_VERSION,
    RagPipeline,
)
from services.rag.search.retrieval_plan import SearchRequest


def _evidence():
    text = "Trẻ em bắt đầu đi học từ 5–7 tuổi tùy tỉnh."
    return [{"id": "S1", "title": "Giáo dục", "text": text,
             "record": {"source_id": "education:v1", "text": text,
                        "source_spans": [{"start": 0, "end": len(text),
                                          "source_start": 0, "source_end": len(text)}]}}]


def test_direct_answer_only_changes_system_instruction_and_claim_limit():
    items = _evidence()
    baseline = messages_for("Trẻ em đi học từ mấy tuổi?", items, policy="baseline")
    direct = messages_for("Trẻ em đi học từ mấy tuổi?", items, policy="direct_answer")
    assert direct[1] == baseline[1]
    assert direct[0]["content"] == DIRECT_ANSWER_SYSTEM
    assert answer_schema(items, policy="direct_answer")["properties"]["claims"]["maxItems"] == 1
    branches = coupled_answer_schema(items, policy="direct_answer")["oneOf"]
    assert branches[0]["properties"]["claims"]["maxItems"] == 1
    assert branches[1]["properties"]["claims"]["maxItems"] == 0


def test_direct_answer_validates_one_claim_and_rejects_background_claims():
    response = {"finish_reason": "stop", "text": json.dumps({"status": "answered", "claims": [
        {"text": "5–7 tuổi", "evidence": [{"id": "S1"}]},
        {"text": "Tùy tỉnh.", "evidence": [{"id": "S1"}]},
    ]}, ensure_ascii=False)}
    with pytest.raises(ValueError, match="invalid_answer_schema"):
        validate_answer(response, _evidence(), policy="direct_answer")

    response["text"] = json.dumps({"status": "answered", "claims": [
        {"text": "5–7 tuổi", "evidence": [{"id": "S1"}]},
    ]}, ensure_ascii=False)
    answer = validate_answer(response, _evidence(), policy="direct_answer")
    assert answer["version"] == DIRECT_ANSWER_VERSION
    assert answer["answer"] == "5–7 tuổi [S1]"
    assert not answer["semantic_grounding_verified"]


def test_direct_answer_pipeline_version_is_explicit():
    class Counter:
        identity = {"unit": "tokens"}

    class Retriever:
        counter = Counter()
        identity = {"retrieval": "fixture"}

    class Generator:
        counter = Counter()
        identity = {"generator": "fixture"}

    pipeline = RagPipeline(Retriever(), generator=Generator(), answer_policy="direct_answer")
    assert pipeline.identity["version"] == DIRECT_ANSWER_RAG_VERSION
    assert pipeline.identity["answer_version"] == DIRECT_ANSWER_VERSION


def test_extractive_policy_runs_through_pipeline_with_source_mapped_citation():
    text = "Trẻ em bắt đầu đi học từ 5–7 tuổi tùy tỉnh."

    class Counter:
        identity = {"unit": "tokens"}

    class Retriever:
        counter = Counter()
        identity = {"retrieval": "fixture"}
        children = {"child-1": {"id": "child-1"}}

        def retrieve(self, request, *, authorize):
            allowed = authorize()
            item = {"id": "child-1", "source_id": "education:v1", "section_path": [],
                    "text": text, "source_spans": [{"start": 0, "end": len(text),
                                                    "source_start": 100, "source_end": 100 + len(text)}]}
            return {"context": {"items": [item] if "child-1" in allowed else []}, "trace": {}}

    class Generator:
        counter = Counter()
        identity = {"generator": "fixture"}
        context_tokens = 4096
        max_new_tokens = 128

        def count_messages(self, messages):
            return len(json.dumps(messages, ensure_ascii=False))

        def generate(self, messages, schema):
            catalog = json.loads(messages[1]["content"])["span_catalog"]
            span = next(span for span in catalog if "5–7" in span["text"])
            return {"finish_reason": "stop", "text": json.dumps({
                "status": "answered", "answer_substring": "5–7",
                "evidence_id": span["evidence_id"], "span_id": span["span_id"]})}

    pipeline = RagPipeline(Retriever(), generator=Generator(), answer_policy="extractive")
    result = pipeline.answer(SearchRequest("Trẻ em đi học từ mấy tuổi?"),
                             authorize=lambda: {"child-1"})
    assert result["status"] == "answered"
    assert result["answer"] == "5–7 [S1]"
    assert result["version"] == EXTRACTIVE_RAG_VERSION
    assert result["answer_version"] == EXTRACTIVE_ANSWER_VERSION
    assert result["claims"][0]["evidence"][0]["source_spans"][0]["start"] == 100
    assert result["citation_location_verified"] is True
    assert result["semantic_grounding_verified"] is False
    assert result["trace"]["answer_policy"] == "extractive"


def test_extractive_reader_validates_refusal_contract():
    raw = {"finish_reason": "stop", "text": json.dumps({
        "status": "insufficient_evidence", "answer_substring": "", "evidence_id": "", "span_id": ""})}
    answer, selected = validate_extractive_answer(raw, _evidence())
    assert answer["status"] == "insufficient_evidence"
    assert answer["claims"] == []
    assert selected == []

    raw["text"] = json.dumps({"status": "insufficient_evidence", "answer_substring": "5–7",
                              "evidence_id": "S1", "span_id": "SP0001"})
    with pytest.raises(ValueError, match="answer_status_claims_conflict"):
        validate_extractive_answer(raw, _evidence())


def test_extractive_fallback_retries_only_validation_failure_with_direct_answer():
    text = "Trẻ em bắt đầu đi học từ 5–7 tuổi tùy tỉnh."

    class Counter:
        identity = {"unit": "tokens"}

    class Retriever:
        counter = Counter()
        identity = {"retrieval": "fixture"}
        children = {"child-1": {"id": "child-1"}}

        def retrieve(self, request, *, authorize):
            allowed = authorize()
            item = {"id": "child-1", "source_id": "education:v1", "section_path": [],
                    "text": text, "source_spans": [{"start": 0, "end": len(text),
                                                    "source_start": 100, "source_end": 100 + len(text)}]}
            return {"context": {"items": [item] if "child-1" in allowed else []}, "trace": {}}

    class Generator:
        counter = Counter()
        identity = {"generator": "fixture"}
        context_tokens = 4096
        max_new_tokens = 128

        def __init__(self):
            self.calls = 0

        def count_messages(self, messages):
            return len(json.dumps(messages, ensure_ascii=False))

        def generate(self, messages, schema):
            self.calls += 1
            if self.calls == 1:
                span = json.loads(messages[1]["content"])["span_catalog"][0]
                return {"finish_reason": "stop", "text": json.dumps({
                    "status": "answered", "answer_substring": "không phải substring",
                    "evidence_id": span["evidence_id"], "span_id": span["span_id"]})}
            return {"finish_reason": "stop", "text": json.dumps({
                "status": "answered", "claims": [{"text": "5–7", "evidence": [{"id": "S1"}]}]})}

    generator = Generator()
    pipeline = RagPipeline(Retriever(), generator=generator, answer_policy="extractive_fallback")
    result = pipeline.answer(SearchRequest("Trẻ em đi học từ mấy tuổi?"),
                             authorize=lambda: {"child-1"})
    assert generator.calls == 2
    assert result["status"] == "answered"
    assert result["answer"] == "5–7 [S1]"
    assert result["version"] == EXTRACTIVE_FALLBACK_RAG_VERSION
    assert result["answer_version"] == EXTRACTIVE_FALLBACK_ANSWER_VERSION
    assert result["trace"]["answer_fallback"] == "answer_not_exact_span_substring"
    assert "answer_substring" in result["trace"]["primary_raw_generation_text"]


def test_adaptive_answer_supports_short_factoids_and_multipart_explanations():
    items = _evidence()
    baseline = messages_for("Trẻ em đi học từ mấy tuổi?", items, policy="baseline")
    adaptive = messages_for("Trẻ em đi học từ mấy tuổi?", items, policy="adaptive_answer")
    assert adaptive[1] == baseline[1]
    assert adaptive[0]["content"] == ADAPTIVE_ANSWER_SYSTEM
    assert "exact contiguous substring" in ADAPTIVE_ANSWER_SYSTEM
    assert "Use exactly one claim" in ADAPTIVE_ANSWER_SYSTEM
    assert "explanation, reason, comparison, procedure, summary" in ADAPTIVE_ANSWER_SYSTEM
    assert answer_schema(items, policy="adaptive_answer")["properties"]["claims"]["maxItems"] == 3

    response = {"finish_reason": "stop", "text": json.dumps({"answer_form": "explanation", "status": "answered", "claims": [
        {"text": "5–7 tuổi", "evidence": [{"id": "S1"}]},
        {"text": "Độ tuổi cụ thể tùy theo tỉnh.", "evidence": [{"id": "S1"}]},
    ]}, ensure_ascii=False)}
    answer = validate_answer(response, items, policy="adaptive_answer")
    assert answer["version"] == ADAPTIVE_ANSWER_VERSION
    assert len(answer["claims"]) == 2
    assert not answer["semantic_grounding_verified"]


def test_adaptive_answer_pipeline_version_is_explicit():
    class Counter:
        identity = {"unit": "tokens"}

    class Retriever:
        counter = Counter()
        identity = {"retrieval": "fixture"}

    class Generator:
        counter = Counter()
        identity = {"generator": "fixture"}

    pipeline = RagPipeline(Retriever(), generator=Generator(), answer_policy="adaptive_answer")
    assert pipeline.identity["version"] == ADAPTIVE_ANSWER_RAG_VERSION
    assert pipeline.identity["answer_version"] == ADAPTIVE_ANSWER_VERSION
    assert pipeline.identity["mrc_reader"] is None


def test_adaptive_factoid_requires_one_short_exact_evidence_substring():
    items = _evidence()
    response = {"finish_reason": "stop", "text": json.dumps({
        "answer_form": "factoid", "status": "answered",
        "claims": [{"text": "5–7 tuổi", "evidence": [{"id": "S1"}]}],
    }, ensure_ascii=False)}
    assert validate_answer(response, items, policy="adaptive_answer")["answer"] == "5–7 tuổi [S1]"

    long_answer = ("Trẻ em bắt đầu đi học từ 5–7 tuổi tùy tỉnh và đây là một câu "
                   "giải thích dài không cần thiết cho câu hỏi factoid")
    items[0]["text"] = long_answer
    items[0]["record"]["text"] = long_answer
    items[0]["record"]["source_spans"][0].update(end=len(long_answer), source_end=len(long_answer))
    response["text"] = json.dumps({
        "answer_form": "factoid", "status": "answered",
        "claims": [{"text": long_answer, "evidence": [{"id": "S1"}]}],
    }, ensure_ascii=False)
    fallback = validate_answer(response, items, policy="adaptive_answer")
    assert fallback["answer_form"] == "explanation"
    assert fallback["answer_form_fallback"] is True

    response["text"] = json.dumps({
        "answer_form": "factoid", "status": "answered", "claims": [
            {"text": "5–7 tuổi", "evidence": [{"id": "S1"}]},
            {"text": "tùy tỉnh", "evidence": [{"id": "S1"}]},
        ]}, ensure_ascii=False)
    fallback = validate_answer(response, items, policy="adaptive_answer")
    assert fallback["answer_form"] == "explanation"
    assert fallback["answer_form_fallback"] is True
