"""Strict one-image external OCR contract for the IDP Tesseract-compatible port.

The adapter deliberately defines a provider-neutral DTO. It does not imply
compatibility with a specific provider until that provider implements and
demonstrates the response contract and a bounded per-page price.
"""

from __future__ import annotations

import base64
import csv
import html
import io
import json
import math
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from PIL import Image

from idp.backends.text_ocr import OCRProviderUnavailable


class OCRUnavailable(OCRProviderUnavailable):
    """OCR could not complete with the configured external provider."""


class ExternalOCRBackend:
    def __init__(
        self,
        *,
        endpoint: str,
        api_key: str,
        model: str,
        provider: str,
        languages: tuple[str, ...] | list[str],
        price_per_page_usd: Decimal | str | float,
        maximum_page_price_guaranteed: bool,
        max_image_bytes: int,
        budget,
        client: httpx.Client | None = None,
    ) -> None:
        parsed = urlsplit(endpoint)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("External OCR endpoint must be credential-free HTTPS")
        if not all(isinstance(value, str) and value.strip() for value in (api_key, model, provider)):
            raise ValueError("External OCR requires explicit credentials and identity")
        if not languages or any(not isinstance(value, str) or not value.strip() for value in languages):
            raise ValueError("External OCR requires a verified language allowlist")
        price = Decimal(str(price_per_page_usd))
        if not price.is_finite() or price <= 0 or maximum_page_price_guaranteed is not True:
            raise ValueError("A positive maximum cost per image is required")
        if type(max_image_bytes) is not int or max_image_bytes < 1 or budget is None:
            raise ValueError("External OCR requires a bounded image and shared budget")
        self.endpoint = endpoint
        self.api_key = api_key
        self.model = model
        self.provider = provider
        self.languages = tuple(languages)
        self.price_per_page = price
        self.max_image_bytes = max_image_bytes
        self.budget = budget
        self.identity = {"adapter": "external-ocr-lines-v1", "provider": provider, "model": model}
        self.client = client or httpx.Client(timeout=30, follow_redirects=False)
        self._owns_client = client is None

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def read(self, image: Path, *, language: str, psm: int, output_format: str, timeout: float) -> bytes:
        """Implement the shared OCR port after the common image normalization step."""
        return self.read_tesseract(
            image, language, psm, output_format=output_format, timeout=timeout
        )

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
        if not isinstance(language, str) or not language.strip():
            raise ValueError("OCR language is required")
        if any(part not in self.languages for part in language.split("+")):
            raise ValueError("OCR language is outside the provider's verified allowlist")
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
            max_prompt_tokens=1,
            max_completion_tokens=0,
            model=self.model,
            provider=self.provider,
            billing_unit="page",
            billable_units=1,
            price_per_unit_usd=self.price_per_page,
        )
        try:
            with self.client.stream(
                "POST",
                self.endpoint,
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={
                    "model": self.model,
                    "language": language,
                    "page_segmentation_mode": str(psm),
                    "image_mime_type": mime,
                    "image_base64": base64.b64encode(content).decode("ascii"),
                    "maximum_pages": 1,
                    "maximum_billable_cost_usd": str(self.price_per_page),
                    "output_contract": "lumi-ocr-lines-v1",
                },
                timeout=min(max(float(timeout), 0.1), 300.0),
                follow_redirects=False,
            ) as response:
                if response.status_code != 200:
                    self.budget.mark_unknown(reservation, reason=f"ocr_http_{response.status_code}")
                    raise OCRUnavailable("External OCR failed; usage requires reconciliation")
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 4_000_000:
                        self.budget.mark_unknown(reservation, reason="ocr_response_too_large")
                        raise OCRUnavailable("External OCR response is too large")
        except (httpx.HTTPError, TimeoutError, OSError) as exc:
            self.budget.mark_unknown(reservation, reason="ocr_transport_unknown")
            raise OCRUnavailable("External OCR outcome is unknown; budget is held") from exc
        try:
            payload = json.loads(raw)
            lines = _validate_response(payload, model=self.model, width=width, height=height)
        except (ValueError, TypeError, KeyError) as exc:
            # Provider calls are priced by page, so a successful HTTP response
            # with malformed content still incurs the conservative page charge.
            self.budget.settle(
                reservation,
                {"cost": str(self.price_per_page), "prompt_tokens": None, "completion_tokens": None},
                provider=self.provider,
            )
            raise OCRUnavailable("External OCR response does not match its contract") from exc
        self.budget.settle(
            reservation,
            {"cost": str(self.price_per_page), "prompt_tokens": None, "completion_tokens": None},
            provider=self.provider,
        )
        return _render(lines, width, height, output_format, provider=self.provider, model=self.model)


def _validate_response(payload, *, model: str, width: int, height: int) -> list[dict]:
    if not isinstance(payload, dict) or payload.get("model") != model:
        raise ValueError("OCR response model identity mismatch")
    usage = payload.get("usage")
    if not isinstance(usage, dict) or type(usage.get("pages")) is not int or usage["pages"] != 1:
        raise ValueError("OCR provider must report exactly one billable page")
    raw_lines = payload.get("lines")
    if not isinstance(raw_lines, list) or len(raw_lines) > 100_000:
        raise ValueError("OCR lines are missing or exceed the response limit")
    result = []
    for line in raw_lines:
        if not isinstance(line, dict) or not isinstance(line.get("words"), list) or not line["words"]:
            raise ValueError("OCR line must contain word-level text and geometry")
        words = []
        for word in line["words"]:
            if not isinstance(word, dict) or not isinstance(word.get("text"), str) or not word["text"].strip():
                raise ValueError("OCR word text is invalid")
            confidence = word.get("confidence")
            if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not math.isfinite(confidence) or not 0 <= confidence <= 100:
                raise ValueError("OCR word confidence is invalid")
            words.append({"text": word["text"], "bbox": _bbox(word.get("bbox"), width, height), "confidence": confidence})
        bbox = _bbox(line.get("bbox"), width, height)
        result.append({"bbox": bbox, "words": words})
    return result


def _bbox(value, width: int, height: int) -> list[int]:
    if (
        not isinstance(value, list)
        or len(value) != 4
        or any(type(part) is not int for part in value)
        or not (0 <= value[0] < value[2] <= width and 0 <= value[1] < value[3] <= height)
    ):
        raise ValueError("OCR coordinates are invalid or outside the source image")
    return value


def _render(lines: list[dict], width: int, height: int, output_format: str, *, provider: str, model: str) -> bytes:
    if output_format == "text":
        return "\n".join(" ".join(word["text"] for word in line["words"]) for line in lines).encode()
    if output_format == "tsv":
        output = io.StringIO()
        writer = csv.writer(output, delimiter="\t", lineterminator="\n")
        writer.writerow(["level", "page_num", "block_num", "par_num", "line_num", "word_num", "left", "top", "width", "height", "conf", "text"])
        for line_no, line in enumerate(lines, 1):
            for word_no, word in enumerate(line["words"], 1):
                left, top, right, bottom = word["bbox"]
                writer.writerow([5, 1, line_no, 1, line_no, word_no, left, top, right-left, bottom-top, round(word["confidence"]), word["text"]])
        return output.getvalue().encode()
    chunks = [
        '<html><head>',
        '<meta name="lumi-ocr-source" content="external_ocr"/>',
        f'<meta name="lumi-ocr-provider" content="{html.escape(provider, quote=True)}"/>',
        f'<meta name="lumi-ocr-model" content="{html.escape(model, quote=True)}"/>',
        '</head><body>',
        f'<div class="ocr_page" title="bbox 0 0 {width} {height}">',
    ]
    for line_no, line in enumerate(lines, 1):
        x1 = min(word["bbox"][0] for word in line["words"])
        y1 = min(word["bbox"][1] for word in line["words"])
        x2 = max(word["bbox"][2] for word in line["words"])
        y2 = max(word["bbox"][3] for word in line["words"])
        chunks.append(f'<span class="ocr_line" title="bbox {x1} {y1} {x2} {y2}; baseline 0 0">')
        for word in line["words"]:
            left, top, right, bottom = word["bbox"]
            chunks.append(f'<span class="ocrx_word" title="bbox {left} {top} {right} {bottom}; x_wconf {round(word["confidence"])}">{html.escape(word["text"])}</span> ')
        chunks.append("</span>")
    chunks.extend(["</div>", "</body></html>"])
    return "\n".join(chunks).encode()
