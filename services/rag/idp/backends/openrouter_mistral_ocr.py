"""Per-page OCR using OpenRouter's pinned Mistral vision model."""

from __future__ import annotations

import base64
import json
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from idp.backends.external_ocr import _render, _validate_response
from idp.backends.text_ocr import OCRProviderUnavailable
from PIL import Image

_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
_MODEL = "mistralai/mistral-small-3.2-24b-instruct"
_PROVIDER = "mistralai"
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
        client: httpx.Client | None = None,
    ) -> None:
        parsed = urlsplit(endpoint)
        if endpoint != _ENDPOINT or parsed.scheme != "https":
            raise ValueError("OCR must use the approved OpenRouter chat completions endpoint")
        if model != _MODEL or provider != "openrouter":
            raise ValueError("OCR must use the approved OpenRouter Mistral model")
        if not isinstance(api_key, str) or not api_key.strip() or budget is None:
            raise ValueError("OpenRouter OCR requires the shared key and budget ledger")
        if not languages or any(not isinstance(value, str) or not value.strip() for value in languages):
            raise ValueError("OpenRouter OCR requires an explicit language allowlist")
        if type(max_image_bytes) is not int or max_image_bytes < 1:
            raise ValueError("OpenRouter OCR requires a bounded image")
        self.endpoint, self.api_key, self.model, self.provider = endpoint, api_key, model, provider
        self.languages = tuple(languages)
        self.max_image_bytes = max_image_bytes
        self.budget = budget
        self.client = client or httpx.Client(timeout=60, follow_redirects=False)
        self._owns_client = client is None
        self.identity = {
            "adapter": "openrouter-mistral-page-ocr-v1",
            "endpoint": endpoint,
            "model": model,
            "provider": provider,
            "upstream_provider": _PROVIDER,
            "max_prompt_tokens": _MAX_PROMPT_TOKENS,
            "max_completion_tokens": _MAX_COMPLETION_TOKENS,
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
            max_prompt_tokens=_MAX_PROMPT_TOKENS,
            max_completion_tokens=_MAX_COMPLETION_TOKENS,
            model=self.model,
            provider=self.provider,
            prompt_price_per_million=_PROMPT_PRICE,
            completion_price_per_million=_COMPLETION_PRICE,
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
            "max_tokens": _MAX_COMPLETION_TOKENS,
            "provider": {"only": [_PROVIDER], "allow_fallbacks": False},
            "response_format": {"type": "json_schema", "json_schema": schema},
            "messages": [
                {"role": "system", "content": "Transcribe only visible text in the image. Preserve reading order and exact language. Return word bounding boxes in source-image pixel coordinates, [left, top, right, bottom]. Do not infer missing text."},
                {"role": "user", "content": [
                    {"type": "text", "text": f"OCR this single page. Languages: {language}. Page segmentation hint: {psm}. Image dimensions: {width}x{height}."},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}"}},
                ]},
            ],
        }
        try:
            with self.client.stream(
                "POST", self.endpoint,
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=request,
                timeout=min(max(float(timeout), 0.1), 300.0),
                follow_redirects=False,
            ) as response:
                if response.status_code != 200:
                    self.budget.mark_unknown(reservation, reason=f"ocr_http_{response.status_code}")
                    raise OCRProviderUnavailable("OpenRouter OCR failed; usage requires reconciliation")
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 4_000_000:
                        self.budget.mark_unknown(reservation, reason="ocr_response_too_large")
                        raise OCRProviderUnavailable("OpenRouter OCR response is too large")
        except (httpx.HTTPError, TimeoutError, OSError) as exc:
            self.budget.mark_unknown(reservation, reason="ocr_transport_unknown")
            raise OCRProviderUnavailable("OpenRouter OCR outcome is unknown; budget is held") from exc

        try:
            body = json.loads(raw)
            usage = body["usage"]
            prompt_tokens = usage["prompt_tokens"]
            completion_tokens = usage["completion_tokens"]
            content_value = body["choices"][0]["message"]["content"]
            if (
                body.get("model") != self.model
                or type(prompt_tokens) is not int
                or not 0 <= prompt_tokens <= _MAX_PROMPT_TOKENS
                or type(completion_tokens) is not int
                or not 0 <= completion_tokens <= _MAX_COMPLETION_TOKENS
                or not isinstance(content_value, str)
            ):
                raise ValueError("OpenRouter OCR usage or response identity is invalid")
            payload = json.loads(content_value)
            if not isinstance(payload, dict):
                raise TypeError("OpenRouter OCR content must be an object")
            payload.update({"model": self.model, "usage": {"pages": 1}})
            lines = _validate_response(payload, model=self.model, width=width, height=height)
        except (ValueError, TypeError, KeyError, IndexError, UnicodeDecodeError) as exc:
            self.budget.mark_unknown(reservation, reason="ocr_response_invalid")
            raise OCRProviderUnavailable("OpenRouter OCR response is invalid; budget is held") from exc

        cost = (
            Decimal(prompt_tokens) * _PROMPT_PRICE + Decimal(completion_tokens) * _COMPLETION_PRICE
        ) / Decimal(1_000_000)
        cost = cost.quantize(Decimal("0.000000000001"), rounding=ROUND_CEILING)
        self.budget.settle(
            reservation,
            {"cost": str(cost), "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
            provider=self.provider,
        )
        return _render(lines, width, height, output_format, provider=self.provider, model=self.model)
