"""Figure readings (BUSINESS_RULES C7): image call, figure-tagged spans, labelled rendering."""

import base64
import json

import httpx
import pytest
from rag.citations.span_mapping import quote_spans
from rag.generation.contracts.evidence import evidence_items, slice_record
from rag.generation.openai_compatible import OpenAICompatibleGenerator
from rag.generation.tasks.qa.render import (
    FIGURE_READING_LABEL,
    figure_of,
    render_answer,
)

FIGURE = {"document_version_id": "v1", "block_id": "p0001_lay_008", "page": 1}


def _generator(handler, **kwargs):
    gen = OpenAICompatibleGenerator(
        "https://openrouter.ai/api/v1", "sk-test", model="text-model", fallback_model="other", **kwargs
    )
    gen._http_client.close()
    gen._http_client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    return gen


def test_generate_with_image_sends_one_image_part_and_never_the_fallback_model():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        body = {"choices": [{"message": {"content": '```json\n{"informative": true}\n```'}, "finish_reason": "stop"}]}
        return httpx.Response(200, json=body)

    gen = _generator(handler)
    try:
        out = gen.generate_with_image("sys", "Đọc hình này.", b"\x89PNG", model="vision-model", timeout=5)
    finally:
        gen.close()
    assert out["text"] == '{"informative": true}' and out["model"] == "vision-model"
    payload = seen[0]
    assert payload["model"] == "vision-model" and payload["temperature"] == 0.0
    assert payload["response_format"] == {"type": "json_object"}
    parts = payload["messages"][1]["content"]
    assert parts[0] == {"type": "text", "text": "Đọc hình này."}
    url = parts[1]["image_url"]["url"]
    assert url.startswith("data:image/png;base64,") and base64.b64decode(url.split(",", 1)[1]) == b"\x89PNG"


def test_generate_with_image_does_not_trip_the_text_circuit_breaker():
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(400, json={"error": "image input not supported"})

    class Breaker:
        failures = 0

        def before_call(self):
            raise AssertionError("vision call must not use the text breaker")

    gen = _generator(handler, circuit_breaker=Breaker())
    try:
        with pytest.raises(OSError, match="HTTP 400"):
            gen.generate_with_image("sys", "t", b"img", timeout=5)
    finally:
        gen.close()
    assert calls["n"] == 1


def test_generate_with_image_rejects_bad_input():
    gen = _generator(lambda r: httpx.Response(200))
    try:
        with pytest.raises(ValueError):
            gen.generate_with_image("s", "t", b"", timeout=5)
        with pytest.raises(ValueError):
            gen.generate_with_image("s", "t", b"x", mime_type="image/svg+xml", timeout=5)
    finally:
        gen.close()


def _reading_item(text: str) -> dict:
    record = {
        "source_id": "src",
        "section_path": ["Đề", "Đọc từ hình (tự động, có thể sai), hình trang 1"],
        "text": text,
        "source_spans": [
            {"start": 0, "end": len(text), "source_start": 0, "source_end": len(text), "page": 1, "figure": FIGURE}
        ],
    }
    return evidence_items([record])[0]


def test_figure_tag_survives_quote_mapping_and_slicing():
    text = "Bảng biến thiên: $y$ tăng từ $5$ đến $6$. Sau đó giảm đến $-3$."
    item = _reading_item(text)
    spans = quote_spans(item, "Sau đó giảm đến $-3$.")
    assert spans[0]["figure"] == FIGURE and spans[0]["page"] == 1
    sliced = slice_record(item["record"], 0, 20)
    assert sliced["source_spans"][0]["figure"] == FIGURE


def test_text_citations_render_unchanged_and_figure_citations_are_labelled():
    text_cite = {"source_id": "src", "quote": "Câu 1", "source_spans": [{"source_id": "src", "start": 5, "end": 10}]}
    fig_cite = {
        "source_id": "src",
        "quote": "y tăng từ 5 đến 6",
        "source_spans": [{"source_id": "src", "start": 0, "end": 17, "figure": FIGURE}],
    }
    answer = {
        "status": "answered",
        "missing_parts": [],
        "claims": [
            {"text": "Câu 1 hỏi số cực trị.", "basis": "source", "evidence": [text_cite]},
            {"text": "Hàm số đạt cực đại bằng 6.", "basis": "source", "evidence": [text_cite, fig_cite]},
        ],
    }
    rendered = render_answer(answer, lambda source_id, spans: {"document_name": "Đề", "page": 1})
    first, second = rendered["claims"]
    assert "label" not in first and first["citations"][0]["location"] == {"document_name": "Đề", "page": 1}
    assert second["label"] == FIGURE_READING_LABEL
    assert second["citations"][0].get("kind") is None
    figure_cite = second["citations"][1]
    assert figure_cite["kind"] == "figure_reading" and figure_cite["location"] is None
    assert figure_cite["figure"] == FIGURE
    assert figure_of(fig_cite) == FIGURE and figure_of(text_cite) is None


def test_generate_with_image_routes_only_to_pinned_providers_that_keep_no_data():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        body = {"choices": [{"message": {"content": '{"informative": false}'}, "finish_reason": "stop"}]}
        return httpx.Response(200, json=body)

    gen = _generator(handler, openrouter_provider="deepinfra")
    try:
        gen.generate_with_image("s", "t", b"img", model="vision-model", timeout=5)
        gen.generate_with_image("s", "t", b"img", model="vision-model", provider="google-vertex", timeout=5)
        gen.generate_with_image("s", "t", b"img", timeout=5)
    finally:
        gen.close()
    # Another model: no text-provider pin, but never a provider that stores prompts.
    assert seen[0]["provider"] == {"data_collection": "deny"}
    assert seen[1]["provider"] == {
        "data_collection": "deny",
        "only": ["google-vertex"],
        "allow_fallbacks": False,
    }
    assert seen[2]["provider"]["only"] == ["deepinfra"]
