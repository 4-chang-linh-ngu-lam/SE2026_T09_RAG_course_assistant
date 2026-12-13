"""Tests for compact schema prompting and quote snapping in OpenAICompatibleGenerator."""

import io
import json
from decimal import Decimal

import pytest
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


def test_openai_compatible_httpx_keepalive_security_and_close():
    import httpx
    import pytest

    gen = OpenAICompatibleGenerator("https://api.example.com", "sk-test", model="deepseek-chat")
    assert gen._http_client is not None

    mode = {"case": "ok"}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/chat/completions"
        if mode["case"] == "redirect":
            return httpx.Response(302, headers={"Location": "https://evil.example.com"})
        if mode["case"] == "oversized":
            return httpx.Response(200, content=b"x" * 2_000_005)
        if mode["case"] == "timeout":
            raise httpx.ReadTimeout("timed out")
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": '{"status":"ok"}'}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 2},
            },
        )

    gen._http_client.close()
    gen._http_client = httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
        timeout=gen.timeout,
    )
    try:
        out = gen.generate([{"role": "user", "content": "hi"}], {"type": "object"})
        assert out["finish_reason"] == "stop"

        mode["case"] = "redirect"
        with pytest.raises(OSError, match="redirect blocked"):
            gen.generate([{"role": "user", "content": "hi"}], {"type": "object"})

        mode["case"] = "oversized"
        with pytest.raises(ValueError, match="byte limit"):
            gen.generate([{"role": "user", "content": "hi"}], {"type": "object"})

        mode["case"] = "timeout"
        with pytest.raises(TimeoutError):
            gen.generate([{"role": "user", "content": "hi"}], {"type": "object"})
    finally:
        gen.close()
    assert gen._http_client is None


def test_source_quote_enums_preserves_coordinate_semicolon_and_snaps_multiline_quotes():
    from rag.citations.source_quotes import source_quote_enums

    h12_text = (
        "• Người ta chứng minh được rằng đường thẳng d có phương trình ax + by = c "
        "chia mặt phẳng toạ độ Oxy thành hai nửa mặt phẳng bờ d:\n\n"
        "- Một nửa mặt phẳng (không kể bờ d) gồm các điểm có toạ độ (x; y) thoả mãn ax + by > c;\n\n"
        "- Nửa mặt phẳng còn lại (không kể bờ d) gồm các điểm có toạ độ (x; y) thoả mãn\n\n"
        "ax + by < c."
    )
    h03_text = (
        "Theo định luật Kirchhoff, ta có\n\n"
        "I_{2} + I_{C1} = I_{1} ⇔ \\frac{V_{1} − V_{2}}{R_{2}} + C_{1}\\frac{dV_{1}}{dt} = "
        "\\frac{V_{s} − V_{1}}{R_{1}},\n"
    )
    ev = evidence_items(
        [
            {
                "source_id": "scan",
                "section_path": ["Trang 25"],
                "text": h12_text,
                "source_spans": [{"start": 0, "end": len(h12_text), "source_start": 0, "source_end": len(h12_text)}],
            },
            {
                "source_id": "native",
                "section_path": ["Trang 19"],
                "text": h03_text,
                "source_spans": [{"start": 0, "end": len(h03_text), "source_start": 0, "source_end": len(h03_text)}],
            },
        ]
    )
    enums = source_quote_enums(ev)
    assert any("(x; y) thoả mãn ax + by > c;" in s for s in enums["S1"])

    responses: list[str] = []

    class FakeResponse(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class FakeOpener:
        def open(self, request, timeout=None):
            content = responses.pop(0)
            payload = {
                "choices": [{"finish_reason": "stop", "message": {"content": content}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            }
            return FakeResponse(json.dumps(payload).encode("utf-8"))

    gen = OpenAICompatibleGenerator("https://api.example.com", "sk-test", model="deepseek-chat")
    gen.opener = FakeOpener()
    pipeline = GroundedTaskPipeline(gen)

    # Multiline wrapped quote in H12 + coordinate (x; y) snaps cleanly and passes schema + lexical checks.
    responses.append(
        json.dumps(
            {
                "status": "answered",
                "claims": [
                    {
                        "text": "Một nửa mặt phẳng gồm các điểm (x; y) thỏa mãn ax + by > c.",
                        "basis": "source",
                        "evidence": [
                            {
                                "id": "S1",
                                "quote": "Một nửa mặt phẳng (không kể bờ d) gồm các điểm có toạ độ (x; y) thoả mãn ax + by > c",
                            }
                        ],
                    },
                    {
                        "text": "Nửa mặt phẳng còn lại gồm các điểm (x; y) thỏa mãn ax + by < c.",
                        "basis": "source",
                        "evidence": [
                            {
                                "id": "S1",
                                "quote": "Nửa mặt phẳng còn lại (không kể bờ d) gồm các điểm có toạ độ (x; y) thoả mãn ax + by < c",
                            }
                        ],
                    },
                ],
                "missing_parts": [],
            },
            ensure_ascii=False,
        )
    )
    res_h12 = answer_quick(pipeline, question="Đường thẳng ax + by = c chia mặt phẳng thành mấy phần?", evidence=ev)
    assert res_h12["status"] == "answered"
    assert len(res_h12["claims"]) == 2

    # Lead-in + formula quote in H03 snaps cleanly to both snippets and passes lexical_gaps.
    responses.append(
        json.dumps(
            {
                "status": "answered",
                "claims": [
                    {
                        "text": "Theo định luật Kirchhoff, tổng dòng I₂ + I_C1 bằng I₁.",
                        "basis": "source",
                        "evidence": [
                            {
                                "id": "S2",
                                "quote": "Theo định luật Kirchhoff, ta có\n\nI_{2} + I_{C1} = I_{1}",
                            }
                        ],
                    }
                ],
                "missing_parts": [],
            },
            ensure_ascii=False,
        )
    )
    res_h03 = answer_quick(pipeline, question="Theo định luật Kirchhoff, I₂ + I_C1 bằng gì?", evidence=ev)
    assert res_h03["status"] == "answered"
    assert len(res_h03["claims"]) == 1


def test_openai_compatible_openrouter_provider_validation_host_check_and_provenance():
    import pytest

    for bad_provider in ("", "   ", 123):
        with pytest.raises(ValueError, match="openrouter_provider"):
            OpenAICompatibleGenerator(
                "https://openrouter.ai/api/v1",
                "sk-test",
                openrouter_provider=bad_provider,  # type: ignore[arg-type]
            )

    with pytest.raises(ValueError, match="OpenRouter URL"):
        OpenAICompatibleGenerator(
            "https://evil.example.com/openrouter.ai",
            "sk-test",
            openrouter_provider="deepinfra",
        )

    evil = OpenAICompatibleGenerator("https://evil.example.com/openrouter.ai", "sk-test")
    assert evil.disable_reasoning is False
    evil.close()

    or_gen = OpenAICompatibleGenerator(
        "https://openrouter.ai/api/v1",
        "sk-test",
        model="deepseek/deepseek-v4.1-flash-1017",
        openrouter_provider="  deepinfra  ",
    )
    assert or_gen.disable_reasoning is True
    assert or_gen.openrouter_provider == "deepinfra"
    assert or_gen.identity["openrouter_provider"] == "deepinfra"

    ev = _sample_evidence()
    payload = json.dumps(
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
                                "Khoảng biến thiên, kí hiệu là R, là hiệu số giữa giá trị "
                                "lớn nhất và giá trị nhỏ nhất trong mẫu số liệu."
                            ),
                        }
                    ],
                }
            ],
            "missing_parts": [],
        },
        ensure_ascii=False,
    )

    class FakeResponse(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class FakeOpener:
        def open(self, request, timeout=None):
            del request, timeout
            body = {
                "choices": [{"finish_reason": "stop", "message": {"content": payload}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8},
            }
            return FakeResponse(json.dumps(body).encode("utf-8"))

    or_gen.opener = FakeOpener()
    res = answer_quick(GroundedTaskPipeline(or_gen), question="Khoảng biến thiên là gì?", evidence=ev)
    assert res["status"] == "answered"
    prov = res["provenance"][-1]
    assert prov["adapter"] == "openai-compatible-generator-1"
    assert prov["model"] == "deepseek/deepseek-v4.1-flash-1017"
    assert prov["external_inference"] is True
    assert prov["openrouter_provider"] == "deepinfra"
    or_gen.close()


def test_openai_compatible_stream_aborts_early_and_closed_client_fails_closed():
    import httpx
    import pytest

    consumed = 0

    class ChunkedStream(httpx.SyncByteStream):
        def __iter__(self):
            nonlocal consumed
            for _ in range(5):
                consumed += 1
                yield b"x" * 700_000

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=ChunkedStream())

    gen = OpenAICompatibleGenerator("https://api.example.com", "sk-test", model="deepseek-chat")
    gen._http_client.close()
    gen._http_client = httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
        timeout=gen.timeout,
    )
    try:
        with pytest.raises(ValueError, match="byte limit"):
            gen.generate([{"role": "user", "content": "hi"}], {"type": "object"})
        assert consumed == 3
    finally:
        gen.close()

    with pytest.raises(OSError, match="closed"):
        gen.generate([{"role": "user", "content": "hi"}], {"type": "object"})


def test_openai_compatible_budget_preflight_nonstring_content_and_nonfinite_json():
    from rag.generation.contracts.errors import (
        ContractError,
        GenerationUnavailable,
        parse_json_object,
    )
    from rag.generation.contracts.schema_subset import SchemaViolation, check

    # Reject NaN/Infinity in JSON parsing and schema checks.
    with pytest.raises(ContractError, match="invalid_json"):
        parse_json_object('{"tolerance": NaN}')
    with pytest.raises(SchemaViolation):
        check({"tolerance": float("nan")}, {"type": "object", "properties": {"tolerance": {"type": "number", "minimum": 0}}})
    with pytest.raises(SchemaViolation, match="non-finite"):
        check({"tolerance": float("nan")}, {"type": "object", "properties": {"tolerance": {"minimum": 0}}})

    # Budget alignment + preflight context overflow check + non-string message content -> GenerationUnavailable.
    gen = OpenAICompatibleGenerator(
        "https://api.example.com",
        "sk-test",
        context_tokens=1024,
        max_new_tokens=300,
        output_ceiling=600,
    )
    try:
        assert gen.effective_max_new_tokens(300) == 600
        with pytest.raises(ValueError, match="exceeds budget"):
            gen.generate([{"role": "user", "content": "a " * 800}], {"type": "object"})

        class FakeResponse(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        class ListContentOpener:
            def open(self, request, timeout=None):
                del request, timeout
                return FakeResponse(
                    json.dumps(
                        {"choices": [{"finish_reason": "stop", "message": {"content": [{"type": "text", "text": "{}"}]}}]}
                    ).encode("utf-8")
                )

        gen.opener = ListContentOpener()
        with pytest.raises(ValueError, match="invalid message content type"):
            gen.generate([{"role": "user", "content": "hi"}], {"type": "object"})

        gen2 = OpenAICompatibleGenerator(
            "https://api.example.com",
            "sk-test",
            context_tokens=4096,
            max_new_tokens=300,
            output_ceiling=600,
        )
        gen2.opener = ListContentOpener()
        try:
            with pytest.raises(GenerationUnavailable):
                GroundedTaskPipeline(gen2).run(
                    QUICK, {"question": "Khoảng biến thiên?", "config": None}, _sample_evidence()[:1]
                )
        finally:
            gen2.close()
    finally:
        gen.close()


def test_openai_compatible_retries_transient_429_and_respects_retry_after(monkeypatch):
    import httpx
    import rag.generation.openai_compatible as oa_mod

    sleep_calls: list[float] = []
    monkeypatch.setattr(oa_mod.time, "sleep", sleep_calls.append)

    attempts = {"count": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] <= 2:
            return httpx.Response(429, headers={"Retry-After": "0.25"})
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": '{"ok": true}'}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 4},
            },
        )

    gen = OpenAICompatibleGenerator(
        "https://api.example.com",
        "sk-test",
        context_tokens=4096,
        max_new_tokens=128,
        output_ceiling=256,
    )
    gen._http_client.close()
    gen._http_client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        out = gen.generate(
            [{"role": "user", "content": "hi"}],
            {"type": "object", "required": ["ok"], "properties": {"ok": {"type": "boolean"}}},
        )
        assert json.loads(out["text"]) == {"ok": True}
        assert attempts["count"] == 3
        assert sleep_calls == [0.25, 0.25]
    finally:
        gen.close()


def test_openai_compatible_budget_guard_reserves_and_settles_openrouter_usage():
    import httpx

    class Budget:
        def __init__(self):
            self.events = []

        def reserve(self, **kwargs):
            self.events.append(("reserve", kwargs))
            return "reservation-1"

        def settle(self, reservation_id, usage, *, provider):
            self.events.append(("settle", reservation_id, dict(usage), provider))

        def reject(self, reservation_id, *, status_code):
            self.events.append(("reject", reservation_id, status_code))

        def mark_unknown(self, reservation_id, *, reason):
            self.events.append(("unknown", reservation_id, reason))

    captured = {}
    budget = Budget()

    def handler(request):
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": "vendor/model",
                "provider": "deepinfra",
                "choices": [{"finish_reason": "stop", "message": {"content": '{"ok":true}'}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 4},
            },
        )

    gen = OpenAICompatibleGenerator(
        "https://openrouter.ai/api/v1",
        "sk-test",
        model="vendor/model",
        context_tokens=4096,
        max_new_tokens=128,
        output_ceiling=256,
        openrouter_provider="deepinfra",
        openrouter_service_tier="flex",
        openrouter_max_price={"prompt": 0.25, "completion": 1.0},
        budget_guard=budget,
    )
    gen._http_client.close()
    gen._http_client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        result = gen.generate([{"role": "user", "content": "hi"}], {"type": "object"})
    finally:
        gen.close()

    assert captured["body"]["provider"] == {
        "only": ["deepinfra"],
        "allow_fallbacks": False,
        "max_price": {"prompt": 0.25, "completion": 1.0},
    }
    assert captured["body"]["service_tier"] == "flex"
    assert captured["body"]["usage"] == {"include": True}
    assert budget.events[0][0] == "reserve"
    assert budget.events[0][1]["model"] == "vendor/model"
    assert budget.events[0][1]["prompt_price_per_million"] == Decimal("0.25")
    assert budget.events[0][1]["completion_price_per_million"] == Decimal("1.0")
    assert budget.events[-1] == (
        "settle",
        "reservation-1",
        {"prompt_tokens": 20, "completion_tokens": 4, "cost": "0.000009"},
        "deepinfra",
    )
    assert result["cost_usd"] == "0.000009"


def test_openai_flex_route_settles_provider_family_response():
    import httpx

    class Budget:
        def __init__(self):
            self.events = []

        def reserve(self, **kwargs):
            self.events.append(("reserve", kwargs))
            return "reservation-1"

        def settle(self, reservation_id, usage, *, provider):
            self.events.append(("settle", reservation_id, dict(usage), provider))

        def reject(self, reservation_id, *, status_code):
            self.events.append(("reject", reservation_id, status_code))

        def mark_unknown(self, reservation_id, *, reason):
            self.events.append(("unknown", reservation_id, reason))

    captured = {}
    budget = Budget()

    def handler(request):
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-5.5",
                "provider": "OpenAI",
                "choices": [
                    {"finish_reason": "stop", "message": {"content": '{"ok":true}'}}
                ],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 133, "cost": "0.0045"},
            },
        )

    gen = OpenAICompatibleGenerator(
        "https://openrouter.ai/api/v1",
        "sk-test",
        model="openai/gpt-5.5",
        context_tokens=4096,
        max_new_tokens=256,
        output_ceiling=256,
        openrouter_provider="openai/flex",
        openrouter_service_tier="flex",
        openrouter_max_price={"prompt": 2.50, "completion": 15.00},
        budget_guard=budget,
    )
    gen._http_client.close()
    gen._http_client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        result = gen.generate([{"role": "user", "content": "hi"}], {"type": "object"})
    finally:
        gen.close()

    assert captured["body"]["provider"] == {
        "only": ["openai/flex"],
        "allow_fallbacks": False,
        "max_price": {"prompt": 2.5, "completion": 15.0},
    }
    assert captured["body"]["service_tier"] == "flex"
    assert result["provider"] == "OpenAI"
    assert result["cost_usd"] == "0.0045"
    assert budget.events[-1] == (
        "settle",
        "reservation-1",
        {"prompt_tokens": 1000, "completion_tokens": 133, "cost": "0.0045"},
        "OpenAI",
    )


def test_openai_flex_route_still_holds_an_unexpected_provider():
    import httpx

    class Budget:
        def __init__(self):
            self.events = []

        def reserve(self, **_kwargs):
            return "reservation-1"

        def settle(self, *_args, **_kwargs):
            self.events.append("settled")

        def reject(self, *_args, **_kwargs):
            self.events.append("rejected")

        def mark_unknown(self, _reservation_id, *, reason):
            self.events.append(("unknown", reason))

    budget = Budget()
    gen = OpenAICompatibleGenerator(
        "https://openrouter.ai/api/v1",
        "sk-test",
        model="openai/gpt-5.5",
        openrouter_provider="openai/flex",
        openrouter_service_tier="flex",
        openrouter_max_price={"prompt": 2.50, "completion": 15.00},
        budget_guard=budget,
    )
    gen._http_client.close()
    gen._http_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                json={
                    "model": "openai/gpt-5.5",
                    "provider": "DeepInfra",
                    "choices": [
                        {"finish_reason": "stop", "message": {"content": '{"ok":true}'}}
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 4, "cost": "0.001"},
                },
            )
        )
    )
    try:
        with pytest.raises(ValueError, match="provider differs"):
            gen.generate([{"role": "user", "content": "hi"}], {"type": "object"})
    finally:
        gen.close()

    assert budget.events == [("unknown", "provider_mismatch")]


def test_openai_compatible_budget_guard_holds_unknown_429_without_retry():
    import httpx

    class Budget:
        def __init__(self):
            self.events = []

        def reserve(self, **_kwargs):
            return "reservation-1"

        def settle(self, *_args, **_kwargs):
            self.events.append("settled")

        def reject(self, *_args, **_kwargs):
            self.events.append("rejected")

        def mark_unknown(self, _reservation_id, *, reason):
            self.events.append(("unknown", reason))

    requests = 0
    budget = Budget()

    def handler(_request):
        nonlocal requests
        requests += 1
        return httpx.Response(429)

    gen = OpenAICompatibleGenerator(
        "https://openrouter.ai/api/v1",
        "sk-test",
        model="vendor/model",
        openrouter_provider="deepinfra",
        openrouter_max_price={"prompt": 0.25, "completion": 1.0},
        budget_guard=budget,
    )
    gen._http_client.close()
    gen._http_client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(OSError, match="budget held"):
            gen.generate([{"role": "user", "content": "hi"}], {"type": "object"})
    finally:
        gen.close()

    assert requests == 1
    assert budget.events == [("unknown", "http_429")]


def test_openai_compatible_sentence_id_prompt_compaction_and_bracket_normalization():
    from rag.generation.openai_compatible import _normalize_response_json
    from rag.generation.tasks.qa.quick import QUICK_V2, answer_quick

    long_records = []
    for i in range(1, 5):
        txt = (
            f"Câu {i}.1 nêu định nghĩa cơ bản về phương trình vi phân cấp {i}. "
            f"Câu {i}.2 nêu điều kiện tồn tại nghiệm duy nhất trên miền xác định. "
            f"Câu {i}.3 nêu công thức nghiệm tổng quát kèm hằng số C1 và C2. "
            f"Câu {i}.4 nêu ví dụ minh họa cụ thể."
        )
        long_records.append(
            {
                "source_id": f"doc-{i}",
                "section_path": ["Chương 1", f"Mục {i}"],
                "text": txt,
                "source_spans": [{"start": 0, "end": len(txt), "source_start": 0, "source_end": len(txt)}],
            }
        )
    ev = evidence_items(long_records)
    schema = QUICK_V2.build_schema({"question": "Phương trình?", "config": TutorConfig().to_dict()}, ev)
    instruction = _schema_instruction(schema)
    # > 12 sentence IDs get compacted in prompt while remaining strictly enforced server-side.
    assert '"S4.4"' not in instruction
    assert '"cite"' in instruction

    fenced = '```json\n{"status":"answered","claims":[{"text":"Có công thức nghiệm.","basis":"source","cite":["[S1.1]"]}]}\n```'
    normalized = json.loads(_normalize_response_json(fenced, schema))
    assert normalized["claims"][0]["cite"] == ["S1.1"]
    assert normalized["missing_parts"] == []

    sent_bodies: list[dict] = []

    class FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    class FakeOpener:
        def open(self, request, timeout=None):
            del timeout
            sent_bodies.append(json.loads(request.data.decode("utf-8")))
            content = json.dumps(
                {
                    "status": "answered",
                    "claims": [
                        {
                            "text": "Định nghĩa cơ bản về phương trình vi phân cấp 1.",
                            "basis": "source",
                            "cite": ["[S1.1]"],
                        }
                    ],
                },
                ensure_ascii=False,
            )
            return FakeResp(
                json.dumps(
                    {
                        "choices": [{"finish_reason": "stop", "message": {"content": content}}],
                        "usage": {"prompt_tokens": 50, "completion_tokens": 20},
                    }
                ).encode("utf-8")
            )

    gen = OpenAICompatibleGenerator("https://api.example.com", "sk-test", model="deepseek-chat")
    gen.opener = FakeOpener()
    try:
        ans = answer_quick(
            GroundedTaskPipeline(gen),
            question="Phương trình vi phân cấp 1?",
            evidence=ev,
            use_sentence_ids=True,
        )
        assert ans["status"] == "answered"
        assert ans["claims"][0]["evidence"][0]["source_id"] == "doc-1"
        assert "[S1.1]" in sent_bodies[0]["messages"][1]["content"]
        assert '"text"' not in sent_bodies[0]["messages"][1]["content"]
    finally:
        gen.close()
