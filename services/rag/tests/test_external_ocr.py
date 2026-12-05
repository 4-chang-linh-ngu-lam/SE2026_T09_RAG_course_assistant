import base64
import json
from pathlib import Path

import httpx
import pymupdf as fitz
import pytest
from idp.backends.external_ocr import ExternalOCRBackend, OCRUnavailable
from idp.backends.text_ocr import (
    configure_external_ocr,
    lines_to_blocks,
    parse_hocr_lines,
    read_tesseract,
)
from idp.canonical.contract import build_block_provenance
from idp.ingest import ingest_file
from idp.input import validation
from PIL import Image


class Budget:
    def __init__(self):
        self.reservations = []
        self.settlements = []
        self.unknown = []

    def reserve(self, **kwargs):
        self.reservations.append(kwargs)
        return "page-reservation"

    def settle(self, reservation, usage, *, provider):
        self.settlements.append((reservation, usage, provider))

    def mark_unknown(self, reservation, *, reason):
        self.unknown.append((reservation, reason))


def _image(path: Path):
    Image.new("RGB", (120, 60), "white").save(path, format="PNG")


def _payload(model="ocr-test"):
    return {
        "model": model,
        "usage": {"pages": 1},
        "lines": [{
            "bbox": [4, 8, 70, 25],
            "words": [
                {"text": "Xin", "bbox": [4, 8, 25, 25], "confidence": 96},
                {"text": "chao", "bbox": [30, 8, 70, 25], "confidence": 92},
            ],
        }],
    }


def test_external_ocr_translates_strict_dto_to_hocr_and_settles_page_budget(tmp_path):
    image = tmp_path / "page.png"
    _image(image)
    budget = Budget()
    requests = []

    def handler(request):
        requests.append(request)
        assert request.headers["Authorization"] == "Bearer fake-key"
        body = __import__("json").loads(request.content)
        assert body["maximum_pages"] == 1
        assert base64.b64decode(body["image_base64"]).startswith(b"\x89PNG")
        return httpx.Response(200, json=_payload())

    client = httpx.Client(transport=httpx.MockTransport(handler))
    backend = ExternalOCRBackend(
        endpoint="https://ocr.example.test/v1/recognize",
        api_key="fake-key", model="ocr-test", provider="provider-test",
        languages=("vie", "eng"),
        price_per_page_usd="0.001", maximum_page_price_guaranteed=True,
        max_image_bytes=100_000, budget=budget, client=client,
    )
    configure_external_ocr(backend, required=True)
    try:
        hocr = read_tesseract(image, tmp_path / "out", "vie", 6, output_format="hocr")
    finally:
        configure_external_ocr(None)
        client.close()
    parsed = parse_hocr_lines(hocr.decode())
    assert len(parsed) == 1
    assert parsed[0]["text"] == "Xin chao"
    assert parsed[0]["source"] == "external_ocr"
    assert parsed[0]["ocr_provider"] == "provider-test"
    block = lines_to_blocks(1, parsed)[0]
    provenance = build_block_provenance(block)
    assert block["source"] == "external_ocr"
    assert provenance["stage"] == "cpu_ocr"
    assert provenance["producer"]["detail"] == {"provider": "provider-test", "model": "ocr-test"}
    assert budget.reservations[0]["max_prompt_tokens"] == 1
    assert budget.settlements[0][1]["cost"] == "0.001"
    assert len(requests) == 1


def test_external_ocr_supports_tsv_and_refuses_local_fallback_when_disabled(tmp_path):
    image = tmp_path / "page.png"
    _image(image)
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=_payload())))
    backend = ExternalOCRBackend(
        endpoint="https://ocr.example.test/v1", api_key="fake", model="ocr-test",
        provider="provider-test", languages=("vie", "eng"), price_per_page_usd="0.001", maximum_page_price_guaranteed=True, max_image_bytes=100_000,
        budget=Budget(), client=client,
    )
    configure_external_ocr(backend, required=True)
    try:
        tsv = read_tesseract(image, tmp_path / "out", "vie", 6, output_format="tsv")
    finally:
        configure_external_ocr(None)
        client.close()
    assert b"left\ttop\twidth\theight" in tsv
    configure_external_ocr(None, required=True)
    try:
        with pytest.raises(RuntimeError, match="no provider is configured"):
            read_tesseract(image, tmp_path / "out", "vie", 6)
    finally:
        configure_external_ocr(None)


def test_external_ocr_timeout_holds_page_cost_for_reconciliation(tmp_path):
    image = tmp_path / "page.png"
    _image(image)
    budget = Budget()
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(503)))
    backend = ExternalOCRBackend(
        endpoint="https://ocr.example.test/v1", api_key="fake", model="ocr-test",
        provider="provider-test", languages=("vie", "eng"), price_per_page_usd="0.001", maximum_page_price_guaranteed=True, max_image_bytes=100_000,
        budget=budget, client=client,
    )
    with pytest.raises(OCRUnavailable, match="reconciliation"):
        backend.read_tesseract(image, "vie", 6, output_format="hocr", timeout=2)
    client.close()
    assert budget.unknown == [("page-reservation", "ocr_http_503")]


def test_ocr_rejects_malformed_geometry(tmp_path):
    image = tmp_path / "page.png"
    _image(image)
    payload = _payload()
    payload["lines"][0]["words"][0]["bbox"] = [0, 0, 999, 20]
    client = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload)))
    backend = ExternalOCRBackend(
        endpoint="https://ocr.example.test/v1", api_key="fake", model="ocr-test",
        provider="provider-test", languages=("vie", "eng"), price_per_page_usd="0.001", maximum_page_price_guaranteed=True, max_image_bytes=100_000,
        budget=Budget(), client=client,
    )
    with pytest.raises(OCRUnavailable, match="contract"):
        backend.read_tesseract(image, "vie", 6, output_format="hocr", timeout=2)
    client.close()


def test_language_selection_uses_verified_external_languages_without_tesseract(monkeypatch):
    class Provider:
        languages = ("vie", "eng")

        def read(self, *_args, **_kwargs):
            return b""

    monkeypatch.setattr(validation, "tesseract_languages", lambda: (_ for _ in ()).throw(AssertionError("must not probe local Tesseract")))
    configure_external_ocr(Provider(), required=True)
    try:
        assert validation.choose_ocr_language(None) == ("vie", True)
        assert validation.choose_ocr_language("eng") == ("eng", False)
        with pytest.raises(validation.InputError) as exc:
            validation.choose_ocr_language("jpn")
        assert exc.value.code == "OCR_LANGUAGE_UNAVAILABLE"
    finally:
        configure_external_ocr(None)


def test_required_external_ocr_never_uses_tesseract_language_probe(monkeypatch):
    monkeypatch.setattr(validation, "tesseract_languages", lambda: (_ for _ in ()).throw(AssertionError("must fail closed before local probe")))
    configure_external_ocr(None, required=True)
    try:
        with pytest.raises(RuntimeError, match="no provider is configured"):
            validation.choose_ocr_language("vie")
    finally:
        configure_external_ocr(None)


def test_native_text_document_ingests_without_ocr_provider_or_local_tesseract(tmp_path, monkeypatch):
    from idp.input import validation

    monkeypatch.setattr(
        validation,
        "tesseract_languages",
        lambda: (_ for _ in ()).throw(AssertionError("native path must not probe Tesseract")),
    )
    path = tmp_path / "native.pdf"
    document = fitz.open()
    page = document.new_page(width=595, height=842)
    page.insert_text((72, 100), "A clear native text paragraph with enough readable words.", fontsize=12)
    document.save(path)
    document.close()

    configure_external_ocr(None, required=True)
    try:
        out = tmp_path / "native-out"
        ingest_file(path, out, profile="general", tables="off", serving_mode="in_process", vlm_mode="off")
    finally:
        configure_external_ocr(None)
    blocks = json.loads((out / "canonical.json").read_text(encoding="utf-8"))["pages"][0]["blocks"]
    assert any("clear native text" in block.get("text", "") for block in blocks)


def test_cloud_ocr_required_rejects_scanned_document_without_provider(tmp_path):
    from idp.backends.text_ocr import OCRProviderUnavailable

    path = tmp_path / "scan.pdf"
    source_image = tmp_path / "scan.png"
    Image.new("RGB", (300, 200), "white").save(source_image)
    document = fitz.open()
    page = document.new_page(width=595, height=842)
    page.insert_image(fitz.Rect(10, 10, 585, 832), filename=str(source_image))
    document.save(path)
    document.close()
    configure_external_ocr(None, required=True)
    try:
        with pytest.raises(OCRProviderUnavailable):
            ingest_file(path, tmp_path / "scan-out", profile="general", serving_mode="in_process", vlm_mode="off")
    finally:
        configure_external_ocr(None)
