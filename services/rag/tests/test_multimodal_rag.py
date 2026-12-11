"""Unit tests for Multimodal Edu RAG (Steps 1-3):
1. Figure/table/chart anchors & safe asset metadata propagation
2. Grounded `media_refs` / `returned_assets` validation (fail-closed)
3. On-demand VLM visual evidence attachment (`attach_visual_evidence` + `RagPipeline`)
"""
from __future__ import annotations

import json

import pytest

from services.rag.generation.rag_answer import (
    answer_schema,
    attach_visual_evidence,
    evidence_items,
    messages_for,
    validate_answer,
)
from services.rag.pipeline import RagPipeline
from services.rag.retrieval.global_summary import build_global_section_context
from services.rag.search.retrieval_plan import SearchRequest, anchors


class _CharCounter:
    identity = {"version": "mm-char-counter-1", "unit": "chars"}

    def count(self, text: str) -> int:
        return len(text)

    def count_messages(self, messages) -> int:
        total = 0
        for m in messages:
            content = m.get("content", "")
            if isinstance(content, str):
                total += len(content)
            elif isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "text":
                        total += len(block.get("text", ""))
        return total


class _CaptureVlmGenerator:
    def __init__(self, payload: dict):
        self.payload = payload
        self.captured_messages = None
        self.captured_schema = None
        self.counter = _CharCounter()
        self.identity = {"version": "fake-vlm-1", "model": "fake-super-vl"}
        self.context_tokens = 16384
        self.max_new_tokens = 512

    def count_messages(self, messages) -> int:
        return self.counter.count_messages(messages)

    def generate(self, messages, schema):
        self.captured_messages = messages
        self.captured_schema = schema
        return {
            "text": json.dumps(self.payload, ensure_ascii=False),
            "finish_reason": "stop",
            "usage": {"prompt_tokens": 120, "completion_tokens": 60},
        }


class _FakeVisualRetriever:
    def __init__(self, children: dict):
        self.children = children
        self.counter = _CharCounter()
        self.identity = {"version": "fake-visual-retriever-1"}

    def retrieve(self, request, *, authorize, **_kwargs):
        allowed = authorize()
        ctx = build_global_section_context(
            self.children,
            list(self.children.keys()),
            allowed,
            query=request.query,
            counter=self.counter,
            max_tokens=8192,
        )
        return {"context": ctx, "results": [], "trace": {"mode": ctx["mode"]}}


def _tiny_png_data_url() -> str:
    return (
        "data:image/png;base64,"
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    )


def test_multimodal_anchors_extract_figures_tables_and_charts():
    assert ("hình", "3.2") in anchors("Giải thích đồ thị ở Hình 3.2 trang 15")
    assert ("trang", "15") in anchors("Giải thích đồ thị ở Hình 3.2 trang 15")
    assert ("bảng", "2.1") in anchors("Tra cứu nhiệt dung riêng trong Bảng 2.1")
    assert ("biểu đồ", "4") in anchors("Nhận xét Biểu đồ 4 về tốc độ phản ứng")
    assert ("figure", "1.4") in anchors("Explain Figure 1.4 and Table 2")
    assert ("table", "2") in anchors("Explain Figure 1.4 and Table 2")


def test_evidence_assets_sanitized_in_prompt_and_media_refs_validated():
    context = {
        "items": [
            {
                "id": "c_fig",
                "source_id": "phys-ch2",
                "section_path": ["Chương 2: Động học", "2.2 Đồ thị vận tốc - thời gian"],
                "text": "Hình 2.1 minh họa đồ thị vận tốc theo thời gian của chuyển động thẳng biến đổi đều.",
                "source_spans": [{"source_start": 0, "source_end": 85}],
                "assets": [
                    {
                        "asset_id": "asset-fig-2-1",
                        "kind": "figure",
                        "label": "Hình 2.1",
                        "page": 18,
                        "caption": "Đồ thị v-t của chuyển động thẳng nhanh dần đều",
                        "image_url": _tiny_png_data_url(),
                        "storage_key": "private/bucket/secret-path.png",
                    }
                ],
            }
        ]
    }
    ev = evidence_items(context)
    msgs = messages_for("Giải thích Hình 2.1", ev, policy="edu_tutor")
    # Text JSON payload must contain safe metadata, never raw image_url or storage_key.
    user_payload = json.loads(msgs[-1]["content"])
    prompt_assets = user_payload["evidence"][0]["assets"]
    assert prompt_assets == [{
        "asset_id": "asset-fig-2-1",
        "kind": "figure",
        "label": "Hình 2.1",
        "page": 18,
        "caption": "Đồ thị v-t của chuyển động thẳng nhanh dần đều",
    }]
    assert "image_url" not in msgs[-1]["content"]
    assert "storage_key" not in msgs[-1]["content"]

    schema = answer_schema(ev, policy="edu_tutor")
    assert schema["properties"]["media_refs"]["items"]["enum"] == ["asset-fig-2-1"]

    good = {
        "status": "answered",
        "correction_note": "",
        "claims": [{"text": "Hình 2.1 thể hiện đồ thị v-t của chuyển động thẳng biến đổi đều.", "evidence": [{"id": "S1"}]}],
        "general_knowledge_note": "",
        "clarification_question": "",
        "media_refs": ["asset-fig-2-1"],
    }
    validated = validate_answer({"finish_reason": "stop", "text": json.dumps(good, ensure_ascii=False)}, ev, policy="edu_tutor")
    assert validated["media_refs"] == ["asset-fig-2-1"]
    assert validated["returned_assets"] == [{
        "asset_id": "asset-fig-2-1",
        "kind": "figure",
        "label": "Hình 2.1",
        "page": 18,
        "caption": "Đồ thị v-t của chuyển động thẳng nhanh dần đều",
        "source_id": "phys-ch2",
        "evidence_id": "S1",
    }]

    # Hallucinated or unauthorized asset_id must be rejected deterministically.
    bad = {**good, "media_refs": ["asset-unauthorized-999"]}
    with pytest.raises(ValueError, match="invalid_media_ref"):
        validate_answer({"finish_reason": "stop", "text": json.dumps(bad, ensure_ascii=False)}, ev, policy="edu_tutor")

    # insufficient_evidence safely strips media_refs instead of crashing a refusal.
    refusal_with_media = {
        "status": "insufficient_evidence",
        "correction_note": "",
        "claims": [],
        "general_knowledge_note": "",
        "clarification_question": "",
        "media_refs": ["asset-fig-2-1"],
    }
    validated_refusal = validate_answer(
        {"finish_reason": "stop", "text": json.dumps(refusal_with_media, ensure_ascii=False)},
        ev,
        policy="edu_tutor",
    )
    assert validated_refusal["status"] == "insufficient_evidence"
    assert validated_refusal["media_refs"] == []
    assert validated_refusal["returned_assets"] == []


def test_attach_visual_evidence_and_pipeline_vlm_integration():
    png_url = _tiny_png_data_url()
    children = {
        "c1": {
            "id": "c1",
            "source_id": "phys-ch2",
            "section_id": "s2.1",
            "section_path": ["Chương 2", "Hình 2.1"],
            "text": "Hình 2.1: Đồ thị v-t có đường thẳng đi lên với độ dốc dương.",
            "source_spans": [{"source_start": 0, "source_end": 62}],
            "assets": [{
                "asset_id": "asset-fig-2-1",
                "kind": "figure",
                "label": "Hình 2.1",
                "page": 18,
                "caption": "Đồ thị v-t",
                "image_url": png_url,
            }],
        },
        "c2": {
            "id": "c2",
            "source_id": "phys-ch2",
            "section_id": "s2.2",
            "section_path": ["Chương 2", "Hình 2.2"],
            "text": "Hình 2.2: Đồ thị độ dịch chuyển d-t.",
            "source_spans": [{"source_start": 63, "source_end": 100}],
            "assets": [{
                "asset_id": "asset-fig-2-2",
                "kind": "figure",
                "label": "Hình 2.2",
                "page": 19,
                "caption": "Đồ thị d-t",
                "image_url": png_url,
            }],
        },
        "c3_secret": {
            "id": "c3_secret",
            "source_id": "secret-class",
            "section_id": "s-secret",
            "section_path": ["Đề thi mật"],
            "text": "Hình 9.9: Đề thi mật.",
            "source_spans": [{"source_start": 0, "source_end": 22}],
            "assets": [{
                "asset_id": "asset-secret-9-9",
                "kind": "figure",
                "label": "Hình 9.9",
                "page": 1,
                "caption": "Ảnh mật",
                "image_url": png_url,
            }],
        },
    }

    gen = _CaptureVlmGenerator({
        "status": "answered",
        "correction_note": "",
        "claims": [{"text": "Đồ thị Hình 2.1 là đường thẳng đi lên với độ dốc dương.", "evidence": [{"id": "S1"}]}],
        "general_knowledge_note": "",
        "clarification_question": "",
        "media_refs": ["asset-fig-2-1"],
    })
    retriever = _FakeVisualRetriever(children)
    pipe = RagPipeline(
        retriever,
        generator=gen,
        answer_policy="edu_tutor",
        enable_visual_evidence=True,
        max_visual_evidence=1,
    )
    res = pipe.answer(
        SearchRequest(query="Giải thích Hình 2.1 và cho xem lại hình"),
        authorize=lambda: {"c1", "c2"},
    )
    assert res["status"] == "answered"
    assert res["media_refs"] == ["asset-fig-2-1"]
    assert res["trace"]["visual_evidence_attached"] == ["asset-fig-2-1"]
    # Verify multipart OpenAI/NIM content was passed to generator, capped at max_visual_evidence=1,
    # prioritizing Hình 2.1 and never including unauthorized asset-secret-9-9.
    user_content = gen.captured_messages[-1]["content"]
    assert isinstance(user_content, list)
    image_blocks = [b for b in user_content if b.get("type") == "image_url"]
    assert len(image_blocks) == 1
    assert image_blocks[0]["image_url"]["url"] == png_url
    assert "asset-secret-9-9" not in json.dumps(gen.captured_schema)

    # Also verify attach_visual_evidence passes text-only messages through unchanged.
    plain_msgs = [{"role": "user", "content": "{}"}]
    out_msgs, attached = attach_visual_evidence(plain_msgs, [{"id": "S1", "text": "no assets"}])
    assert out_msgs == plain_msgs
    assert attached == []
