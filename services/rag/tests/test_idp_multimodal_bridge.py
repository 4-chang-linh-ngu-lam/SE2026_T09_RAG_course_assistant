"""Unit tests for IDP -> Multimodal RAG bridge & NIM VLM adapters (Steps 1-3)."""
from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path

import fitz

from services.rag.idp.rag_bridge import canonical_to_rag_chunks
from services.rag.idp.vlm_enricher import (
    enrich_canonical_figures_vlm,
    ingest_scanned_pdf_vlm,
)
from services.rag.ingestion.idp import run_idp


def _make_sample_png_bytes(width: int = 120, height: int = 80) -> bytes:
    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            r, g, b = (220, 30, 30) if abs(y - (height - x * height / width)) < 4 else (255, 255, 255)
            row.extend((r, g, b))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")


class _FakeVlmGenerator:
    def __init__(self, responses: list[dict]):
        self._responses = list(responses)
        self.calls = 0

    def generate(self, messages, schema):
        self.calls += 1
        payload = self._responses[min(self.calls - 1, len(self._responses) - 1)]
        return {"finish_reason": "stop", "text": json.dumps(payload, ensure_ascii=False)}


def test_canonical_to_rag_chunks_preserves_tables_figures_latex_and_filters_decorative(tmp_path: Path):
    assets_dir = tmp_path / "assets"
    assets_dir.mkdir()
    fig_file = assets_dir / "fig_3_2.png"
    fig_file.write_bytes(_make_sample_png_bytes())
    logo_file = assets_dir / "logo.png"
    logo_file.write_bytes(_make_sample_png_bytes(32, 32))

    canonical = {
        "source_path": "vatli10_ch3.pdf",
        "pages": [
            {
                "page_number": 15,
                "blocks": [
                    {
                        "block_id": "b1",
                        "type": "Text",
                        "section_path": ["Chương 3: Động học", "3.2 Đồ thị v-t"],
                        "text": "Định luật II Newton có công thức F = m * a.",
                    },
                    {
                        "block_id": "b2",
                        "type": "Picture",
                        "section_path": ["Chương 3: Động học", "3.2 Đồ thị v-t"],
                        "caption": "Hình 3.2: Đồ thị vận tốc theo thời gian",
                        "description": "Đường thẳng màu đỏ đi lên từ trái sang phải.",
                        "visual_facts": {"fact_1": "Độ dốc dương"},
                        "figure_kind": "informative",
                        "asset_paths": ["assets/fig_3_2.png"],
                    },
                    {
                        "block_id": "b3",
                        "type": "Picture",
                        "section_path": ["Chương 3: Động học", "3.2 Đồ thị v-t"],
                        "caption": "Logo nhà xuất bản",
                        "figure_kind": "decorative",
                        "asset_paths": ["assets/logo.png"],
                    },
                    {
                        "block_id": "b4",
                        "type": "Table",
                        "section_path": ["Chương 3: Động học", "3.3 Bảng số liệu"],
                        "caption": "Bảng 3.1: Gia tốc theo lực",
                        "markdown": "| F (N) | a (m/s^2) |\n|---|---|\n| 10 | 2 |",
                    },
                ],
            }
        ],
    }

    chunks = canonical_to_rag_chunks(
        canonical,
        source_id="src-phys-10",
        base_dir=tmp_path,
        include_image_data_urls=True,
    )
    assert len(chunks) == 2
    fig_chunk = chunks[0]
    assert "Mô tả hình ảnh: Đường thẳng màu đỏ đi lên" in fig_chunk["text"]
    assert "Logo nhà xuất bản" not in fig_chunk["text"]
    assert len(fig_chunk["assets"]) == 1
    assert fig_chunk["assets"][0]["label"] == "Hình 3.2"
    assert fig_chunk["assets"][0]["page"] == 15
    assert fig_chunk["assets"][0]["image_url"].startswith("data:image/png;base64,")
    assert fig_chunk["source_spans"][0]["end"] == len(fig_chunk["text"])

    tbl_chunk = chunks[1]
    assert "| 10 | 2 |" in tbl_chunk["text"]
    assert tbl_chunk["assets"][0]["kind"] == "table"
    assert tbl_chunk["assets"][0]["label"] == "Bảng 3.1"


def test_enrich_canonical_figures_vlm_and_digital_pdf_run_idp(tmp_path: Path):
    # Create a real digital PDF containing Vietnamese text + an embedded PNG chart.
    pdf_path = tmp_path / "lesson_phys.pdf"
    png_bytes = _make_sample_png_bytes()
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 72), "Chuong 3: Dong hoc - Hinh 3.2 Do thi van toc theo thoi gian", fontsize=14)
    page.insert_text((72, 100), "Trong chuyen dong thang nhanh dan deu, van toc tang deu theo thoi gian.", fontsize=11)
    page.insert_image(fitz.Rect(72, 130, 320, 300), stream=png_bytes)
    doc.save(pdf_path)
    doc.close()

    fake_vlm = _FakeVlmGenerator([{
        "figure_kind": "informative",
        "label": "Hình 3.2",
        "description": "Đồ thị có một đường thẳng màu đỏ đi lên thể hiện vận tốc tăng đều.",
        "key_facts": ["Đường biểu diễn màu đỏ đi lên"],
    }])
    out_dir = tmp_path / "out_digital"
    report, _passed = run_idp(
        pdf_path,
        out_dir,
        language="vie",
        describe_figures_vlm=True,
        vlm_generator=fake_vlm,
    )
    assert report.get("vlm_figure_enrichment", {}).get("informative", 0) >= 1
    assert fake_vlm.calls >= 1

    chunks = canonical_to_rag_chunks(
        out_dir / "canonical.json",
        source_id="src-digital-pdf",
        include_image_data_urls=True,
    )
    all_assets = [a for ch in chunks for a in ch.get("assets", ())]
    assert any(a["kind"] == "figure" and a.get("image_url", "").startswith("data:image/png;base64,") for a in all_assets)
    assert any("đường thẳng màu đỏ đi lên" in ch["text"] for ch in chunks)


def test_scanned_pdf_vlm_fallback_produces_valid_canonical_and_chunks(tmp_path: Path):
    # Create an image-only PDF (no text layer -> digital route raises NEEDS_OCR_ENGINE).
    scanned_pdf = tmp_path / "scanned_notes.pdf"
    png_bytes = _make_sample_png_bytes(240, 160)
    doc = fitz.open()
    page = doc.new_page(width=400, height=300)
    page.insert_image(fitz.Rect(20, 20, 380, 280), stream=png_bytes)
    doc.save(scanned_pdf)
    doc.close()

    fake_vlm = _FakeVlmGenerator([{
        "section_title": "Định luật Ôm",
        "markdown": "## Định luật Ôm\nCông thức: $I = U / R$.",
        "has_visual_figure": True,
        "figure_summary": "Sơ đồ mạch điện gồm nguồn U và điện trở R.",
    }])
    out_dir = tmp_path / "out_scanned"
    result = ingest_scanned_pdf_vlm(scanned_pdf, out_dir, generator=fake_vlm, language="vie")
    assert result["report"]["ingestion_auto_publish_pass"] is True
    assert (out_dir / "canonical.json").is_file()
    assert (out_dir / "pages" / "p0001.md").is_file()

    chunks = canonical_to_rag_chunks(out_dir / "canonical.json", source_id="src-scanned", include_image_data_urls=True)
    assert any("I = U / R" in ch["text"] for ch in chunks)
    assert any(a["kind"] == "figure" for ch in chunks for a in ch.get("assets", ()))

    # Also verify enrich_canonical_figures_vlm skips already-described figures cleanly.
    _, stats = enrich_canonical_figures_vlm(result["canonical"], base_dir=out_dir, generator=fake_vlm)
    assert stats["processed"] == 0


def test_local_ocr_fallback_and_ooxml_docx_without_pandoc(tmp_path: Path):
    import zipfile
    from types import SimpleNamespace
    from services.rag.idp.local_ocr import ingest_scanned_pdf_local_ocr

    # 1. Local OCR fallback on image-only PDF using a lightweight fake OCR engine.
    scanned_pdf = tmp_path / "scan_local.pdf"
    doc = fitz.open()
    page = doc.new_page(width=400, height=300)
    page.insert_image(fitz.Rect(10, 10, 390, 290), stream=_make_sample_png_bytes(200, 140))
    doc.save(scanned_pdf)
    doc.close()

    def fake_ocr(_arr):
        return SimpleNamespace(
            txts=["BÀI 1: LIÊN HỢP QUỐC", "Ngày 24/10/1945 thành lập với 51 nước.", "Hình 3. Trụ sở Liên hợp quốc"],
            boxes=[[[10, 10], [200, 10], [200, 30], [10, 30]], [[10, 50], [300, 50], [300, 70], [10, 70]], [[10, 100], [250, 100], [250, 120], [10, 120]]],
        )

    out_ocr = tmp_path / "out_local_ocr"
    res = ingest_scanned_pdf_local_ocr(scanned_pdf, out_ocr, ocr_engine=fake_ocr)
    assert res["report"]["ingestion_auto_publish_pass"] is True
    chunks = canonical_to_rag_chunks(out_ocr / "canonical.json", source_id="src-local-ocr")
    assert any("24/10/1945" in ch["text"] for ch in chunks)
    assert any(a["kind"] == "figure" for ch in chunks for a in ch.get("assets", ()))

    # 2. Fast scanned-PDF precheck routes scanned PDF straight to OCR without full digital scan.
    from services.rag.ingestion.idp import _is_likely_scanned_pdf

    assert _is_likely_scanned_pdf(scanned_pdf) is True

    # 3. Full-page diagonal watermark suppression drops tilted boxes & triggers clean second pass.
    calls = {"n": 0}

    def watermarked_ocr(_arr):
        calls["n"] += 1
        if calls["n"] == 1:
            return SimpleNamespace(
                txts=["TAILIEU.VN", "BÀI 15: ĐỊNH LUẬT II NEWTON", "CAM SAO CHEP"],
                boxes=[
                    [[10, 120], [210, 20], [220, 40], [20, 140]],  # tilted diagonal
                    [[40, 50], [340, 50], [340, 70], [40, 70]],    # horizontal real text
                    [[50, 220], [250, 120], [260, 140], [60, 240]],  # tilted diagonal
                ],
            )
        return SimpleNamespace(
            txts=["BÀI 15: ĐỊNH LUẬT II NEWTON", "a = F / m"],
            boxes=[
                [[40, 50], [340, 50], [340, 70], [40, 70]],
                [[40, 90], [200, 90], [200, 110], [40, 110]],
            ],
        )

    out_wm = tmp_path / "out_wm"
    res_wm = ingest_scanned_pdf_local_ocr(scanned_pdf, out_wm, ocr_engine=watermarked_ocr)
    assert calls["n"] == 2
    wm_block = res_wm["canonical"]["pages"][0]["blocks"][0]
    assert "TAILIEU.VN" not in wm_block["text"]
    assert "a = F / m" in wm_block["text"]
    assert any(f["code"] == "FULL_PAGE_WATERMARK_SUPPRESSED" for f in wm_block["review_flags"])

    # 4. Blurry / messy handwriting (low OCR confidence) fails closed to NEEDS_REVIEW without VLM,
    #    and escalates cleanly to VLM when a vlm_generator is supplied.
    def low_conf_ocr(_arr):
        return SimpleNamespace(
            txts=["chữ viết tay mờ 1", "không rõ 2"],
            boxes=[[[10, 10], [200, 10], [200, 30], [10, 30]], [[10, 50], [200, 50], [200, 70], [10, 70]]],
            scores=[0.42, 0.51],
        )

    res_low = ingest_scanned_pdf_local_ocr(
        scanned_pdf, tmp_path / "out_low", ocr_engine=low_conf_ocr, enable_preprocess=False
    )
    assert res_low["report"]["ingestion_auto_publish_pass"] is False
    assert any(f["code"] == "LOW_OCR_CONFIDENCE" for f in res_low["canonical"]["pages"][0]["blocks"][0]["review_flags"])

    vlm_rescue = _FakeVlmGenerator([{
        "section_title": "Bài tập viết tay",
        "markdown": "Công thức: $F = m \\cdot a$.",
        "has_visual_figure": False,
        "figure_summary": "",
    }])
    res_rescued = ingest_scanned_pdf_local_ocr(
        scanned_pdf, tmp_path / "out_rescued", ocr_engine=low_conf_ocr,
        vlm_generator=vlm_rescue, enable_preprocess=False,
    )
    assert res_rescued["report"]["ingestion_auto_publish_pass"] is True
    rescued_block = res_rescued["canonical"]["pages"][0]["blocks"][0]
    assert "F = m" in rescued_block["text"]
    assert any(f["code"] == "VLM_ESCALATED_HARD_PAGE" for f in rescued_block["review_flags"])
