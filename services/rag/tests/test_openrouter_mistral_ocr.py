import json

import httpx
import pytest
from idp.backends.text_ocr import OCRProviderUnavailable
from PIL import Image
from rag.idp.backends.openrouter_mistral_ocr import (
    OpenRouterMistralOCRBackend,
)

MODEL = "mistralai/mistral-small-3.2-24b-instruct"


class _Budget:
    def __init__(self):
        self.events = []

    def reserve(self, **kwargs):
        self.events.append(("reserve", kwargs))
        return "reservation-1"

    def settle(self, reservation, usage, *, provider):
        self.events.append(("settle", reservation, usage, provider))

    def mark_unknown(self, reservation, *, reason):
        self.events.append(("unknown", reservation, reason))


def _payload():
    return {
        "lines": [
            {
                "bbox": [1, 1, 19, 9],
                "words": [
                    {"text": "Xin", "bbox": [1, 1, 8, 9], "confidence": 90},
                    {"text": "chao", "bbox": [10, 1, 19, 9], "confidence": 88},
                ],
            }
        ]
    }


def test_openrouter_mistral_ocr_pins_provider_and_settles_shared_budget(tmp_path):
    image = tmp_path / "page.png"
    Image.new("RGB", (20, 10), "white").save(image)
    budget = _Budget()

    def handle(request):
        body = json.loads(request.content)
        assert request.url == "https://openrouter.ai/api/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer secret-fixture"
        assert body["model"] == MODEL
        assert body["provider"] == {
            "only": ["DeepInfra"],
            "allow_fallbacks": False,
            "max_price": {"prompt": 0.075, "completion": 0.20},
        }
        assert body["usage"] == {"include": True}
        assert body["response_format"]["type"] == "json_schema"
        assert body["messages"][1]["content"][1]["type"] == "image_url"
        return httpx.Response(
            200,
            headers={"x-generation-id": "gen-fixture-123"},
            json={
                "model": MODEL,
                "usage": {"prompt_tokens": 100, "completion_tokens": 30, "cost": "0.0000135"},
                "choices": [{"message": {"content": json.dumps(_payload())}}],
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handle))
    backend = OpenRouterMistralOCRBackend(
        endpoint="https://openrouter.ai/api/v1/chat/completions",
        api_key="secret-fixture",
        model=MODEL,
        provider="openrouter",
        languages=("vie", "eng"),
        max_image_bytes=100_000,
        budget=budget,
        client=client,
    )

    result = backend.read_tesseract(
        image, "vie+eng", 3, output_format="text", timeout=5
    )

    assert result == b"Xin chao"
    assert budget.events[0][0] == "reserve"
    assert budget.events[0][1]["model"] == MODEL
    assert budget.events[0][1]["provider"] == "openrouter"
    assert budget.events[1][0] == "settle"
    assert budget.events[1][2]["prompt_tokens"] == 100
    assert budget.events[1][2]["completion_tokens"] == 30
    assert backend.last_generation_id == "gen-fixture-123"
    assert "secret-fixture" not in repr(backend.identity)
    client.close()


def test_openrouter_mistral_ocr_holds_budget_if_usage_is_invalid(tmp_path):
    image = tmp_path / "page.png"
    Image.new("RGB", (20, 10), "white").save(image)
    budget = _Budget()
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                json={
                    "model": MODEL,
                    "usage": {"prompt_tokens": 25_000, "completion_tokens": 1, "cost": "0.0018752"},
                    "choices": [{"message": {"content": json.dumps(_payload())}}],
                },
            )
        )
    )
    backend = OpenRouterMistralOCRBackend(
        endpoint="https://openrouter.ai/api/v1/chat/completions",
        api_key="secret-fixture",
        model=MODEL,
        provider="openrouter",
        languages=("vie",),
        max_image_bytes=100_000,
        budget=budget,
        client=client,
    )

    with pytest.raises(OCRProviderUnavailable, match="response is invalid; budget is held"):
        backend.read_tesseract(image, "vie", 3, output_format="text", timeout=5)

    assert budget.events[-1][0] == "unknown"
    client.close()


def test_openrouter_mistral_ocr_settles_cost_for_invalid_structured_output(tmp_path):
    image = tmp_path / "page.png"
    Image.new("RGB", (20, 10), "white").save(image)
    budget = _Budget()
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                json={
                    "model": MODEL,
                    "usage": {"prompt_tokens": 20, "completion_tokens": 12, "cost": "0.0000039"},
                    "choices": [{"message": {"content": "not-json"}}],
                },
            )
        )
    )
    backend = OpenRouterMistralOCRBackend(
        endpoint="https://openrouter.ai/api/v1/chat/completions",
        api_key="secret-fixture",
        model=MODEL,
        provider="openrouter",
        languages=("vie",),
        max_image_bytes=100_000,
        budget=budget,
        client=client,
    )

    with pytest.raises(OCRProviderUnavailable, match="invalid structured output; usage settled"):
        backend.read_tesseract(image, "vie", 3, output_format="text", timeout=5)

    assert [event[0] for event in budget.events] == ["reserve", "settle"]
    client.close()


def test_openrouter_mistral_ocr_settles_cost_and_captures_id_on_model_identity_mismatch(tmp_path):
    image = tmp_path / "page.png"
    Image.new("RGB", (20, 10), "white").save(image)
    budget = _Budget()
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                headers={"x-generation-id": "gen-mismatch-123"},
                json={
                    "model": "mistralai/mistral-small-3.2-alias",
                    "usage": {"prompt_tokens": 20, "completion_tokens": 12, "cost": "0.0000039"},
                    "choices": [{"message": {"content": json.dumps(_payload())}}],
                },
            )
        )
    )
    backend = OpenRouterMistralOCRBackend(
        endpoint="https://openrouter.ai/api/v1/chat/completions",
        api_key="secret-fixture",
        model=MODEL,
        provider="openrouter",
        languages=("vie",),
        max_image_bytes=100_000,
        budget=budget,
        client=client,
    )

    with pytest.raises(OCRProviderUnavailable, match="model identity mismatch; usage settled"):
        backend.read_tesseract(image, "vie", 3, output_format="text", timeout=5)

    assert [event[0] for event in budget.events] == ["reserve", "settle"]
    assert backend.last_generation_id == "gen-mismatch-123"
    client.close()
