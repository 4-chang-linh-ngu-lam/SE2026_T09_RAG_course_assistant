"""Tests for compact schema prompting and quote snapping in OpenAICompatibleGenerator."""

import io
import json

from rag.generation.contracts.evidence import evidence_items
from rag.generation.openai_compatible import (
    OpenAICompatibleGenerator,
    _compact_schema_for_prompt,
    _schema_instruction,
)
from rag.generation.pipeline import GroundedTaskPipeline
from rag.generation.policy.config import TutorConfig
from rag.generation.tasks.qa.quick import QUICK, answer_quick


def _sample_evidence():
    records = [
        {
            "source_id": "doc-1",
            "section_path": ["Chương 1", "Bài 1"],
            "text": (
                "Khoảng biến thiên, kí hiệu là R, là hiệu số giữa giá trị lớn nhất "
                "và giá trị nhỏ nhất trong mẫu số liệu. "
                "Khoảng biến thiên rất dễ bị ảnh hưởng bởi giá trị bất thường. "
                "Khi các giá trị trong mẫu số liệu tập trung gần nhau thì khoảng biến thiên nhỏ. "
                "Ngược lại, chỉ cần một giá trị ngoại lệ rất lớn hoặc rất nhỏ cũng làm R tăng mạnh."
            ),
            "source_spans": [{"start": 0, "end": 329, "source_start": 0, "source_end": 329}],
        },
        {
            "source_id": "doc-2",
            "section_path": ["Chương 1", "Bài 2"],
            "text": (
                "Khoảng tứ phân vị là hiệu số giữa tứ phân vị thứ ba và tứ phân vị thứ nhất. "
                "Đại lượng này đo độ phân tán của nửa giữa mẫu số liệu và ít bị ảnh hưởng bởi ngoại lệ. "
                "Để tính khoảng tứ phân vị ta cần sắp xếp mẫu số liệu theo thứ tự không giảm. "
                "Sau đó xác định trung vị của nửa dưới và nửa trên để tính hiệu Q3 trừ Q1."
            ),
            "source_spans": [{"start": 0, "end": 313, "source_start": 0, "source_end": 313}],
        },
        {
            "source_id": "doc-3",
            "section_path": ["Chương 1", "Bài 3"],
            "text": (
                "Phương sai và độ lệch chuẩn đo mức độ phân tán quanh số trung bình cộng. "
                "Giá trị phương sai càng nhỏ thì các số liệu càng tập trung gần giá trị trung bình. "
                "Độ lệch chuẩn là căn bậc hai số học của phương sai và có cùng đơn vị đo với mẫu số liệu. "
                "Hai số đặc trưng này thường được dùng khi phân phối số liệu tương đối đối xứng."
            ),
            "source_spans": [{"start": 0, "end": 324, "source_start": 0, "source_end": 324}],
        },
    ]
    return evidence_items(records)


def test_compact_schema_prompt_omits_giant_quote_enums():
    ev = _sample_evidence()
    schema = QUICK.build_schema({"config": TutorConfig().to_dict()}, ev)
    raw_len = len(json.dumps(schema, ensure_ascii=False, separators=(",", ":")))
    compact_len = len(
        json.dumps(_compact_schema_for_prompt(schema), ensure_ascii=False, separators=(",", ":"))
    )
    instruction = _schema_instruction(schema)
    assert "Khoảng biến thiên, kí hiệu là R" not in instruction
    assert "Phương sai và độ lệch chuẩn" not in instruction
    assert compact_len < raw_len
    assert len(instruction) < raw_len


def test_openai_compatible_snaps_valid_quotes_and_rejects_fabricated_quotes():
    ev = _sample_evidence()
    responses: list[str] = []
    sent_bodies: list[dict] = []

    class FakeResponse(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class FakeOpener:
        def open(self, request, timeout=None):
            sent_bodies.append(json.loads(request.data.decode("utf-8")))
            content = responses.pop(0)
            payload = {
                "choices": [{"finish_reason": "stop", "message": {"content": content}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            }
            return FakeResponse(json.dumps(payload).encode("utf-8"))

    gen = OpenAICompatibleGenerator("https://api.example.com", "sk-test", model="deepseek-chat")
    gen.opener = FakeOpener()
    pipeline = GroundedTaskPipeline(gen)

    # 1. Valid quote with minor whitespace difference snaps cleanly to schema enum.
    responses.append(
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
                                "quote": (
                                    "Khoảng biến thiên,  kí hiệu là R, là hiệu số giữa giá trị "
                                    "lớn nhất và giá trị nhỏ nhất trong mẫu số liệu."
                                ),
                            }
                        ],
                    }
                ],
            },
            ensure_ascii=False,
        )
    )
    ok_res = answer_quick(pipeline, question="Khoảng biến thiên là gì?", evidence=ev)
    assert ok_res["status"] == "answered"
    assert len(ok_res["claims"]) == 1
    assert "Khoảng biến thiên, kí hiệu là R" not in sent_bodies[0]["messages"][0]["content"]

    # 2. Fabricated quote is NOT snapped and gets rejected cleanly across attempts.
    bad_payload = json.dumps(
        {
            "status": "answered",
            "claims": [
                {
                    "text": "Đây là câu bịa đặt.",
                    "basis": "source",
                    "evidence": [{"id": "S1", "quote": "Câu này hoàn toàn không tồn tại trong tài liệu."}],
                }
            ],
            "missing_parts": [],
        },
        ensure_ascii=False,
    )
    responses.extend([bad_payload, bad_payload])
    bad_res = answer_quick(pipeline, question="Khoảng biến thiên là gì?", evidence=ev)
    assert bad_res["status"] == "insufficient_evidence"
    assert bad_res["refusal_reason"] == "schema_violation"
