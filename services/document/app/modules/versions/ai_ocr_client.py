"""Bounded internal OCR client; external provider credentials stay in AI service."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

import httpx
from pydantic import SecretStr

_MAX_RESPONSE_BYTES = 32_000_000


class AIServiceOCRClient:
    def __init__(
        self,
        base_url: str,
        service_key: SecretStr,
        languages: tuple[str, ...],
        *,
        timeout_seconds: float = 300.0,
        client: httpx.Client | None = None,
    ) -> None:
        parsed = urlsplit(base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or not languages
        ):
            raise ValueError("Invalid AI OCR service configuration")
        if not service_key.get_secret_value().strip():
            raise ValueError("AI OCR service credential is empty")
        self.base_url = base_url.rstrip("/")
        self._service_key = service_key.get_secret_value()
        self.languages = tuple(languages)
        self.timeout_seconds = timeout_seconds
        self.client = client or httpx.Client(
            follow_redirects=False,
            trust_env=False,
            timeout=timeout_seconds,
        )
        self._owns_client = client is None
        self.identity = {"adapter": "ai-service-ocr-proxy-v1"}

    def read(
        self,
        image: Path,
        *,
        language: str,
        psm: int,
        output_format: str,
        timeout: float,
    ) -> bytes:
        if output_format not in {"hocr", "tsv", "text"}:
            raise ValueError("Unsupported OCR output format")
        if any(part not in self.languages for part in language.split("+")):
            raise ValueError("OCR language is outside the configured allowlist")
        content = Path(image).read_bytes()
        if not content or len(content) > _MAX_RESPONSE_BYTES:
            raise ValueError("OCR image is empty or exceeds the request limit")
        suffix = Path(image).suffix.lower()
        media_type = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}.get(
            suffix
        )
        if media_type is None:
            raise ValueError("OCR image type is unsupported")
        try:
            with self.client.stream(
                "POST",
                f"{self.base_url}/internal/v1/idp-ocr/page",
                params={
                    "language": language,
                    "psm": psm,
                    "output_format": output_format,
                },
                headers={
                    "X-Service-Key": self._service_key,
                    "Content-Type": media_type,
                },
                content=content,
                timeout=min(max(float(timeout), 0.1), self.timeout_seconds),
            ) as response:
                if response.status_code != 200:
                    raise RuntimeError("AI OCR service is unavailable")
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > _MAX_RESPONSE_BYTES:
                        raise RuntimeError("AI OCR response exceeds the limit")
                if not raw:
                    raise RuntimeError("AI OCR service returned an empty response")
                return bytes(raw)
        except (httpx.HTTPError, TimeoutError) as exc:
            raise RuntimeError("AI OCR service request failed") from exc

    def close(self) -> None:
        if self._owns_client:
            self.client.close()
