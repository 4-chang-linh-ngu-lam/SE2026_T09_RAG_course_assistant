"""Per-page OCR using OpenRouter's pinned Mistral vision model."""

from __future__ import annotations

import base64
import json
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from PIL import Image

from idp.backends.external_ocr import _render, _validate_response
from idp.backends.text_ocr import OCRProviderUnavailable

_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
_OPENROUTER_PROVIDER = "DeepInfra"
_PROMPT_PRICE = Decimal("0.075")
_COMPLETION_PRICE = Decimal("0.20")
_MAX_PROMPT_TOKENS = 20_000
_MAX_COMPLETION_TOKENS = 4096


class OpenRouterMistralOCRBackend:
    """OCR one rendered page and charge reported tokens to the shared ledger."""

    def __init__(
        self,
        *,
        endpoint: str,
        api_key: str,
        model: str,
        provider: str,
        languages: tuple[str, ...] | list[str],
        max_image_bytes: int,
        budget,
        openrouter_provider: str = _OPENROUTER_PROVIDER,
        prompt_price_per_million: Decimal | str | float = _PROMPT_PRICE,
        completion_price_per_million: Decimal | str | float = _COMPLETION_PRICE,
        max_prompt_tokens: int = _MAX_PROMPT_TOKENS,
        max_completion_tokens: int = _MAX_COMPLETION_TOKENS,
        client: httpx.Client | None = None,
    ) -> None:
        parsed = urlsplit(endpoint)
        if endpoint != _ENDPOINT or parsed.scheme != "https":
            raise ValueError("OCR must use the approved OpenRouter chat completions endpoint")
        if not isinstance(model, str) or not model.strip() or provider != "openrouter":
            raise ValueError("OCR must use a pinned model through OpenRouter")
        if not isinstance(api_key, str) or not api_key.strip() or budget is None:
            raise ValueError("OpenRouter OCR requires the shared key and budget ledger")
        if not languages or any(not isinstance(value, str) or not value.strip() for value in languages):
            raise ValueError("OpenRouter OCR requires an explicit language allowlist")
        if type(max_image_bytes) is not int or max_image_bytes < 1:
            raise ValueError("OpenRouter OCR requires a bounded image")
        if not isinstance(openrouter_provider, str) or not openrouter_provider.strip():
            raise ValueError("OpenRouter OCR requires a pinned upstream provider")
        prompt_price = Decimal(str(prompt_price_per_million))
        completion_price = Decimal(str(completion_price_per_million))
        if not prompt_price.is_finite() or prompt_price <= 0 or not completion_price.is_finite() or completion_price <= 0:
            raise ValueError("OpenRouter OCR requires explicit token prices")
        if type(max_prompt_tokens) is not int or max_prompt_tokens < 1 or type(max_completion_tokens) is not int or max_completion_tokens < 1:
            raise ValueError("OpenRouter OCR token limits must be positive integers")
        self.endpoint, self.api_key, self.model, self.provider = endpoint, api_key, model, provider
        self.openrouter_provider = openrouter_provider
        self.prompt_price = prompt_price
        self.completion_price = completion_price
        self.max_prompt_tokens = max_prompt_tokens
        self.max_completion_tokens = max_completion_tokens
        self.languages = tuple(languages)
        self.max_image_bytes = max_image_bytes
        self.budget = budget
        self.client = client or httpx.Client(timeout=60, follow_redirects=False)
        self._owns_client = client is None
        self.last_generation_id: str | None = None
        self.identity = {
            "adapter": "openrouter-mistral-page-ocr-v1",
            "endpoint": endpoint,
            "model": model,
            "provider": provider,
            "upstream_provider": openrouter_provider,
            "max_prompt_tokens": max_prompt_tokens,
            "max_completion_tokens": max_completion_tokens,
        }

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def read(self, image: Path, *, language: str, psm: int, output_format: str, timeout: float) -> bytes:
        return self.read_tesseract(image, language, psm, output_format=output_format, timeout=timeout)

    def read_tesseract(
        self,
        image: Path,
        language: str,
        psm: int | str,
        *,
        output_format: str,
        timeout: float,
    ) -> bytes:
        if output_format not in {"hocr", "tsv", "text"}:
            raise ValueError("unsupported OCR output format")
        if not isinstance(language, str) or not language.strip() or any(
            part not in self.languages for part in language.split("+")
        ):
            raise ValueError("OCR language is outside the configured allowlist")
        try:
            with Image.open(image) as opened:
                if opened.format not in {"PNG", "JPEG"} or opened.width < 1 or opened.height < 1:
                    raise ValueError("OCR input must be a nonempty PNG or JPEG")
                width, height = opened.size
                mime = "image/png" if opened.format == "PNG" else "image/jpeg"
                opened.verify()
            content = Path(image).read_bytes()
        except (OSError, ValueError) as exc:
            raise ValueError("OCR image is invalid") from exc
        if not content or len(content) > self.max_image_bytes:
            raise ValueError("OCR image exceeds the configured byte limit")

        reservation = self.budget.reserve(
            max_prompt_tokens=self.max_prompt_tokens,
            max_completion_tokens=self.max_completion_tokens,
            model=self.model,
            provider=self.provider,
            prompt_price_per_million=self.prompt_price,
            completion_price_per_million=self.completion_price,
        )
        schema = {
            "name": "ocr_page",
            "strict": True,
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "required": ["billable_pages", "lines"],
                "properties": {
                    "billable_pages": {"type": "integer", "enum": [1]},
                    "lines": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["bbox", "words"],
                            "properties": {
                                "bbox": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4},
                                "words": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "additionalProperties": False,
                                        "required": ["text", "bbox", "confidence"],
                                        "properties": {
                                            "text": {"type": "string"},
                                            "bbox": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4},
                                            "confidence": {"type": "number", "minimum": 0, "maximum": 100},
                                        },
                                    },
                                },
                            },
                        },
                    },
                },
            },
        }
        request = {
            "model": self.model,
            "temperature": 0,
            "max_tokens": self.max_completion_tokens,
            "provider": {
                "only": [self.openrouter_provider],
                "allow_fallbacks": False,
                "max_price": {
                    "prompt": float(self.prompt_price),
                    "completion": float(self.completion_price),
                },
            },
            "usage": {"include": True},
            "response_format": {"type": "json_schema", "json_schema": schema},
            "messages": [
                {"role": "system", "content": "Transcribe all visible text and mathematical expressions in the image accurately, preserving Vietnamese diacritics, math symbols, fractions, exponents, sets, inequalities, and reading order. For any geometric figure, diagram, or labeled illustration (e.g., Hình 1, Hình 2), include a concise bracketed Vietnamese description of the shape and its visible vertex labels on its line (e.g., '[Hình 1: hình chữ nhật MNPQ]'). Return word bounding boxes in source-image pixel coordinates, [left, top, right, bottom]. Do not solve exercises or invent unseen text."},
                {"role": "user", "content": [
                    {"type": "text", "text": f"OCR this single page. Languages: {language}. Page segmentation hint: {psm}. Image dimensions: {width}x{height}."},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}"}},
                ]},
            ],
        }
        generation_id: str | None = None
        self.last_generation_id = None
        try:
            with self.client.stream(
                "POST", self.endpoint,
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=request,
                timeout=min(max(float(timeout), 0.1), 300.0),
                follow_redirects=False,
            ) as response:
                generation_id = response.headers.get("x-generation-id")
                self.last_generation_id = generation_id
                if response.status_code != 200:
                    suffix = f"_{generation_id}" if generation_id else ""
                    self.budget.mark_unknown(reservation, reason=f"ocr_http_{response.status_code}{suffix}")
                    raise OCRProviderUnavailable("OpenRouter OCR failed; usage requires reconciliation")
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 4_000_000:
                        self.budget.mark_unknown(reservation, reason="ocr_response_too_large")
                        raise OCRProviderUnavailable("OpenRouter OCR response is too large")
        except (httpx.HTTPError, TimeoutError, OSError) as exc:
            suffix = f"_{generation_id}" if generation_id else ""
            self.budget.mark_unknown(reservation, reason=f"ocr_transport{suffix}")
            raise OCRProviderUnavailable("OpenRouter OCR outcome is unknown; budget is held") from exc

        try:
            body = json.loads(raw)
            usage = body["usage"]
            prompt_tokens = usage["prompt_tokens"]
            completion_tokens = usage["completion_tokens"]
            reported_cost = usage["cost"]
            if (
                type(prompt_tokens) is not int
                or not 0 <= prompt_tokens <= self.max_prompt_tokens
                or type(completion_tokens) is not int
                or not 0 <= completion_tokens <= self.max_completion_tokens
            ):
                raise ValueError("OpenRouter OCR usage or response identity is invalid")
            cost = Decimal(str(reported_cost))
            if not cost.is_finite() or cost < 0:
                raise ValueError("OpenRouter reported cost is invalid")
        except (ValueError, TypeError, KeyError, IndexError, UnicodeDecodeError) as exc:
            suffix = f"_{generation_id}" if generation_id else ""
            self.budget.mark_unknown(reservation, reason=f"ocr_usage_unknown{suffix}")
            raise OCRProviderUnavailable("OpenRouter OCR response is invalid; budget is held") from exc

        self.budget.settle(
            reservation,
            {"cost": str(cost), "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
            provider=self.provider,
        )
        if body.get("model") != self.model:
            raise OCRProviderUnavailable("OpenRouter OCR model identity mismatch; usage settled")
        try:
            content_value = body["choices"][0]["message"]["content"]
            if not isinstance(content_value, str):
                raise TypeError("OpenRouter OCR content must be text")
            payload = json.loads(content_value)
            if not isinstance(payload, dict):
                raise TypeError("OpenRouter OCR content must be an object")
            payload.update({"model": self.model, "usage": {"pages": 1}})
            lines = _validate_response(payload, model=self.model, width=width, height=height)
        except (ValueError, TypeError, KeyError, IndexError, UnicodeDecodeError) as exc:
            raise OCRProviderUnavailable("OpenRouter OCR returned invalid structured output; usage settled") from exc
        return _render(lines, width, height, output_format, provider=self.provider, model=self.model)
