from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from app.common.config import Settings
from app.modules.versions.ai_ocr_client import AIServiceOCRClient
from app.modules.versions.idp_runner import run_idp_for_version


def test_ai_ocr_client_posts_image_to_internal_budgeted_endpoint(tmp_path: Path):
    image = tmp_path / "page.png"
    image.write_bytes(b"png-bytes")
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["key"] = request.headers["X-Service-Key"]
        captured["content_type"] = request.headers["Content-Type"]
        captured["body"] = request.content
        return httpx.Response(200, content=b"<html>hocr</html>")

    transport = httpx.Client(transport=httpx.MockTransport(handler))
    client = AIServiceOCRClient(
        "http://ai.internal:8001",
        SecretStr("test-service-secret"),
        ("vie", "eng"),
        client=transport,
    )
    try:
        result = client.read(
            image,
            language="vie+eng",
            psm=6,
            output_format="hocr",
            timeout=10,
        )
    finally:
        client.close()

    assert result == b"<html>hocr</html>"
    assert captured == {
        "url": "http://ai.internal:8001/internal/v1/idp-ocr/page?language=vie%2Beng&psm=6&output_format=hocr",
        "key": "test-service-secret",
        "content_type": "image/png",
        "body": b"png-bytes",
    }


def test_ai_ocr_client_fails_closed_without_fallback_on_service_error(tmp_path: Path):
    image = tmp_path / "page.jpg"
    image.write_bytes(b"jpeg-bytes")
    client = AIServiceOCRClient(
        "http://ai.internal:8001",
        SecretStr("test-service-secret"),
        ("vie",),
        client=httpx.Client(transport=httpx.MockTransport(lambda _r: httpx.Response(503))),
    )
    try:
        with pytest.raises(RuntimeError, match="AI OCR service is unavailable"):
            client.read(image, language="vie", psm=3, output_format="hocr", timeout=10)
    finally:
        client.close()


def test_ai_ocr_client_rejects_unallowed_language_without_request(tmp_path: Path):
    image = tmp_path / "page.png"
    image.write_bytes(b"png-bytes")
    client = AIServiceOCRClient(
        "http://ai.internal:8001",
        SecretStr("test-service-secret"),
        ("vie",),
        client=httpx.Client(transport=httpx.MockTransport(lambda _r: pytest.fail("network call"))),
    )
    try:
        with pytest.raises(ValueError, match="allowlist"):
            client.read(image, language="eng", psm=3, output_format="hocr", timeout=10)
    finally:
        client.close()


def test_enabled_document_external_ocr_fails_closed_without_ai_service_config(tmp_path: Path):
    source = tmp_path / "notes.txt"
    source.write_text("A native text fixture", encoding="utf-8")
    config = Settings(
        idp_package_path=Path(__file__).resolve().parents[2] / "rag",
        idp_external_ocr_enabled=True,
        ai_api_url=None,
        ai_internal_service_secret=None,
    )
    from app.modules.versions.idp_runner import _ensure_idp_importable

    _ensure_idp_importable(config)
    from idp.backends.text_ocr import configure_external_ocr

    try:
        outcome = run_idp_for_version(source, tmp_path / "out", config=config, file_type="TXT")
    finally:
        configure_external_ocr(None, required=False)

    assert outcome.status == "FAILED"


def test_disabled_external_ocr_fails_scanned_documents_without_local_tesseract(
    tmp_path: Path, monkeypatch
):
    source = Path(__file__).resolve().parents[2] / "rag/tests/fixtures/generated/scan.pdf"
    assert source.is_file()
    config = Settings(
        idp_package_path=Path(__file__).resolve().parents[2] / "rag",
        idp_external_ocr_enabled=False,
    )
    from app.modules.versions.idp_runner import _ensure_idp_importable

    _ensure_idp_importable(config)
    from idp.backends import text_ocr

    monkeypatch.setattr(
        text_ocr.subprocess,
        "run",
        lambda *_args, **_kwargs: pytest.fail("local Tesseract must not run in the demo"),
    )
    outcome = run_idp_for_version(source, tmp_path / "out", config=config, file_type="PDF")

    assert outcome.status == "FAILED"
    assert outcome.error_code == "OCR_UNAVAILABLE"
