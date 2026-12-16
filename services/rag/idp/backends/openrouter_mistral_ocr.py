"""Per-page OCR using OpenRouter's pinned Mistral vision model."""

from __future__ import annotations

import base64
import io
import json
import logging
import math
import sys
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from PIL import Image

from idp.backends.external_ocr import _render, _validate_response
from idp.backends.text_ocr import OCRProviderUnavailable

_LOGGER = logging.getLogger(__name__)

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
                orig_width, orig_height = opened.size
                mime = "image/png" if opened.format == "PNG" else "image/jpeg"
                if max(orig_width, orig_height) > 1600:
                    scale = 1600.0 / max(orig_width, orig_height)
                    resized = opened.convert("RGB").resize(
                        (max(1, int(orig_width * scale)), max(1, int(orig_height * scale))),
                        Image.Resampling.LANCZOS,
                    )
                    buf = io.BytesIO()
                    resized.save(buf, format="JPEG", quality=92, optimize=True)
                    content = buf.getvalue()
                    width, height = resized.size
                    mime = "image/jpeg"
                else:
                    width, height = orig_width, orig_height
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
                "required": ["lines"],
                "properties": {
                    "lines": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["text", "bbox", "confidence"],
                            "properties": {
                                "text": {"type": "string"},
                                "bbox": {"type": "array", "items": {"type": "integer"}},
                                "confidence": {"type": "number"},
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
                {"role": "system", "content": "Transcribe all visible text and mathematical expressions line-by-line in reading order. Preserve Vietnamese diacritics, math symbols, fractions, exponents, sets, and inequalities accurately. For any geometric figure, diagram, or labeled illustration (e.g., Hình 1, Hình 2, or A, B, C, D underneath each image), carefully inspect the shape geometry (right angles, equal sides, parallel bases, grid alignment — accurately distinguishing hình chữ nhật, hình vuông, hình thoi, hình thang cân, hình bình hành, tam giác, hình tròn) and always bind the figure's visible label directly inside a concise bracketed Vietnamese description on its own line (e.g., '[Hình 1: hình chữ nhật MNPQ]', '[Hình 3: hình thoi TIRS]', '[Hình 4: hình thang cân EFGH]', or '[Hình A: biển báo cấm đi ngược chiều, hình tròn có vạch ngang ở giữa]'). Return strict JSON: {\"lines\": [{\"text\": \"...\", \"bbox\": [left, top, right, bottom], \"confidence\": 98}]} with pixel coordinates within the image dimensions. Do not solve exercises or invent unseen text."},
                {"role": "user", "content": [
                    {"type": "text", "text": f"OCR this single page line-by-line. Languages: {language}. Image dimensions: {width}x{height}."},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{base64.b64encode(content).decode('ascii')}"}},
                ]},
            ],
        }
        if self.model.startswith("google/"):
            request["reasoning"] = {"effort": "low"}
        generation_id: str | None = None
        self.last_generation_id = None
        try:
            raw = bytearray()
            for attempt_idx, rf in enumerate((
                {"type": "json_schema", "json_schema": schema},
                {"type": "json_object"},
            )):
                request["response_format"] = rf
                raw = bytearray()
                with self.client.stream(
                    "POST", self.endpoint,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json=request,
                    timeout=min(max(float(timeout), 120.0), 300.0),
                    follow_redirects=False,
                ) as response:
                    generation_id = response.headers.get("x-generation-id")
                    self.last_generation_id = generation_id
                    if response.status_code == 400 and attempt_idx == 0:
                        err_snippet = response.read().decode("utf-8", errors="replace")[:250]
                        print(f"OCR_RETRY_JSON_OBJECT status=400 body={err_snippet}", file=sys.stderr, flush=True)
                        continue
                    if response.status_code != 200:
                        err_snippet = ""
                        try:
                            err_snippet = response.read().decode("utf-8", errors="replace")[:300]
                        except Exception:
                            pass
                        print(f"OCR_HTTP_ERR status={response.status_code} body={err_snippet}", file=sys.stderr, flush=True)
                        suffix = f"_{generation_id}" if generation_id else ""
                        self.budget.mark_unknown(reservation, reason=f"ocr_http_{response.status_code}{suffix}")
                        raise OCRProviderUnavailable(f"OpenRouter OCR HTTP {response.status_code}")
                    for chunk in response.iter_bytes():
                        raw.extend(chunk)
                        if len(raw) > 4_000_000:
                            self.budget.mark_unknown(reservation, reason="ocr_response_too_large")
                            raise OCRProviderUnavailable("OpenRouter OCR response is too large")
                break
        except (httpx.HTTPError, TimeoutError, OSError) as exc:
            print(f"OCR_TRANSPORT_ERR type={type(exc).__name__}", file=sys.stderr, flush=True)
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
        reported_model = str(body.get("model") or "")
        if reported_model != self.model and not reported_model.startswith(f"{self.model}:"):
            print(f"OCR_MODEL_MISMATCH expected={self.model} got={reported_model}", file=sys.stderr, flush=True)
            raise OCRProviderUnavailable("OpenRouter OCR model identity mismatch; usage settled")
        try:
            content_value = body["choices"][0]["message"]["content"]
            if not isinstance(content_value, str):
                raise TypeError("OpenRouter OCR content must be text")
            cleaned = content_value.strip()
            if cleaned.startswith("```"):
                cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else cleaned[3:]
                if cleaned.endswith("```"):
                    cleaned = cleaned[:-3].strip()
            payload = json.loads(cleaned)
            if not isinstance(payload, dict):
                raise TypeError("OpenRouter OCR content must be an object")
            raw_lines = payload.get("lines")
            if not isinstance(raw_lines, list):
                raise ValueError("OpenRouter OCR lines missing")
            lines = _normalize_ocr_lines(raw_lines, width=width, height=height)
            payload.update({"model": self.model, "usage": {"pages": 1}, "lines": lines})
            lines = _validate_response(payload, model=self.model, width=width, height=height)
        except (ValueError, TypeError, KeyError, IndexError, UnicodeDecodeError) as exc:
            print(f"OCR_PARSE_ERR type={type(exc).__name__} err={str(exc)[:250]}", file=sys.stderr, flush=True)
            raise OCRProviderUnavailable(f"OpenRouter OCR invalid structured output: {exc}") from exc
        return _render(lines, width, height, output_format, provider=self.provider, model=self.model)


def _clamp_bbox(raw, width: int, height: int, *, fallback_top: int, fallback_bottom: int) -> list[int]:
    if isinstance(raw, list) and len(raw) == 4 and all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in raw):
        x0 = max(0, min(width - 1, int(round(raw[0]))))
        y0 = max(0, min(height - 1, int(round(raw[1]))))
        x1 = max(x0 + 1, min(width, int(round(raw[2]))))
        y1 = max(y0 + 1, min(height, int(round(raw[3]))))
        return [x0, y0, x1, y1]
    y0 = max(0, min(height - 1, fallback_top))
    y1 = max(y0 + 1, min(height, fallback_bottom))
    return [0, y0, max(1, width), y1]


def _normalize_ocr_lines(raw_lines: list, *, width: int, height: int) -> list[dict]:
    normalized: list[dict] = []
    total = max(1, len(raw_lines))
    band_h = max(1, height // total)
    for idx, line in enumerate(raw_lines):
        if not isinstance(line, dict):
            continue
        fallback_top = min(height - 1, idx * band_h)
        fallback_bottom = min(height, max(fallback_top + 1, (idx + 1) * band_h))
        # Preserve the Vision model's reading order with full-width sequential bands
        # so multi-column A/B/C/D options or [ymin, xmin, ymax, xmax] coordinates never scramble lines.
        line_bbox = [0, fallback_top, max(1, width), fallback_bottom]
        if isinstance(line.get("words"), list) and line["words"]:
            words = []
            for word in line["words"]:
                if not isinstance(word, dict):
                    continue
                wtext = str(word.get("text") or "").strip()
                if not wtext:
                    continue
                conf = word.get("confidence", 95)
                if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not math.isfinite(conf):
                    conf = 95.0
                conf = max(0.0, min(100.0, float(conf)))
                wbbox = _clamp_bbox(word.get("bbox"), width, height, fallback_top=line_bbox[1], fallback_bottom=line_bbox[3])
                words.append({"text": wtext, "bbox": wbbox, "confidence": conf})
            if words:
                normalized.append({"bbox": line_bbox, "words": words})
            continue
        text = str(line.get("text") or "").strip()
        if not text:
            continue
        conf = line.get("confidence", 95)
        if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not math.isfinite(conf):
            conf = 95.0
        conf = max(0.0, min(100.0, float(conf)))
        tokens = [tok for tok in text.split() if tok]
        if not tokens:
            continue
        x0, y0, x1, y1 = line_bbox
        span_w = max(1, x1 - x0)
        total_chars = max(1, sum(len(t) for t in tokens))
        cursor = float(x0)
        words = []
        for tok in tokens:
            share = max(1.0, span_w * (len(tok) / total_chars))
            wx0 = max(0, min(width - 1, int(round(cursor))))
            wx1 = max(wx0 + 1, min(width, int(round(cursor + share))))
            words.append({"text": tok, "bbox": [wx0, y0, wx1, y1], "confidence": conf})
            cursor += share
        normalized.append({"bbox": line_bbox, "words": words})
    return normalized
