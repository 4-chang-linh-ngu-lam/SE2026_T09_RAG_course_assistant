from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw

from idp.backends import vision_ocr as local_region
from idp.backends.native.pdf import (
    _encoding_issues,
    _pdf_span_gap,
    _pdf_span_text,
)
from idp.backends.text_ocr import parse_hocr_lines
from idp.canonical import audit_canonical
from idp.processing.figure import prepare_page_figures
from idp.processing.formula import validate_latex
from idp.processing.reading_order import _native_reading_order
from idp.processing.table import RuledTableDetector


def test_figure_caption_and_markdown_survive_export_relocation(tmp_path):
    asset = tmp_path / "assets" / "chart.png"
    asset.parent.mkdir()
    Image.new("RGB", (10, 10)).save(asset)
    figure = {"block_id": "chart", "block_type": "Chart", "bbox": [20, 20, 120, 120], "asset_paths": [str(asset)]}
    caption = {"block_id": "caption", "block_type": "Text", "bbox": [30, 125, 110, 140], "text": "Hình T.1a"}
    page = {"page_size": [200, 200], "blocks": [figure, caption]}
    prepare_page_figures(page, tmp_path)
    assert figure["caption"] == caption["text"]
    assert figure["markdown"] == "![Hình T.1a](../assets/chart.png)"
    exported = {
        "pages": [{"page_id": 1, "status": "ok", "blocks": [
            {"type": "Chart", "block_id": "chart", "source": "test", "asset_paths": ["/results/output/assets/chart.png"]},
        ]}],
    }
    audit = audit_canonical(exported, asset_path_mapping=("/results/output", tmp_path))
    assert audit["checks"]["assets_present"]["pass"]
    exported["pages"][0]["blocks"][0]["asset_paths"] = ["/results/output/../outside.png"]
    audit = audit_canonical(exported, asset_path_mapping=("/results/output", tmp_path))
    assert not audit["checks"]["assets_present"]["pass"]


def test_structured_regions_use_loopback_gguf_for_formulas(monkeypatch):
    read = Mock(return_value={"latex": "x^2"})
    monkeypatch.setattr(local_region, "read_region", read)
    reader = local_region.PaddleGGUFFormulaReader("http://127.0.0.1:8111")
    assert reader("crop.png", 3) == {"latex": "x^2"}
    assert not reader.cacheable
    read.assert_called_once_with(
        "crop.png", "Equation", base_url="http://127.0.0.1:8111", timeout=3,
        max_tokens=512, model="paddleocr-vl-1.6", prompt_profile="paddleocr",
    )
    with pytest.raises(local_region.LocalRegionError, match="loopback"):
        local_region.PaddleGGUFFormulaReader("https://example.com")


def test_latex_checks_delimiter_commands_without_matching_arrows():
    reaction = r"^{14}_{6}C\rightarrow{^{14}_{7}N}+e^{-}+\overline{{{\nu}}}_{e}"
    assert validate_latex(reaction).valid
    assert validate_latex(r"\left(x\leftarrow y\right)").valid
    assert not validate_latex(r"x\right)").valid
    assert not validate_latex(r"\right)x\left(").valid


def test_native_formula_fragments_on_the_same_row_read_left_to_right():
    lead = {"kind": "text", "bbox": [141.7, 509.0, 283.9, 519.9], "size": 11}
    matrix = {"kind": "text", "bbox": [294.8, 502.2, 316.3, 526.7], "size": 11}
    right = {"kind": "text", "bbox": [326.0, 509.0, 495.9, 521.6], "size": 11}
    assert _native_reading_order([matrix, right, lead]) == [lead, matrix, right]
    assert _encoding_issues("a + · · · + z") == []
    assert _encoding_issues("a ·b ·c ·d") == ["middle_dot_substitution"]


def test_native_spacing_respects_math_glyph_gap_between_spans():
    left = {"chars": [{"c": "ụ", "bbox": (20, 0, 25, 10)}]}
    right = {"size": 8, "chars": [{"c": "1", "origin": (29, 8)}]}
    assert _pdf_span_gap(left, right)
    right["chars"][0]["origin"] = (25.5, 8)
    assert not _pdf_span_gap(left, right)


def test_hocr_keeps_independent_line_types_and_their_geometry():
    def line(kind, text, top):
        return (
            f'<span class="ocr_{kind}" title="bbox 0 {top} 90 {top + 12}">'
            f'<span class="ocrx_word" title="bbox 1 {top} 70 {top + 12}; x_wconf 99">'
            f'<strong>{text}</strong></span></span>'
        )

    hocr = "".join(line(kind, text, index * 20) for index, (kind, text) in enumerate(
        [("header", "Ví dụ 6",), ("line", "a = 13"), ("textfloat", "Ghi chú"), ("caption", "Hình 3.17")]
    ))
    lines = parse_hocr_lines(hocr)
    assert [item["text"] for item in lines] == ["Ví dụ 6", "a = 13", "Ghi chú", "Hình 3.17"]
    assert [item["bbox"][1] for item in lines] == [0, 20, 40, 60]


def test_native_spacing_uses_glyph_gap_inside_prose_span():
    chars = [
        {"c": char, "origin": (left, 10), "bbox": (left, 0, right, 10)}
        for char, left, right in [("x", 0, 5), ("ạ", 5, 10), ("l", 14, 16), ("à", 16, 21)]
    ]
    assert _pdf_span_text({"font": "LMRoman10-Regular", "size": 11, "chars": chars}, horizontal=True) == "xạ là"
    assert _pdf_span_text({"font": "LMMathItalic10-Regular", "size": 11, "chars": chars}, horizontal=True) == "xạlà"


def test_cpu_detector_finds_ruled_grid_with_merged_cell_but_not_callout(tmp_path):
    image = Image.new("RGB", (600, 650), "white")
    draw = ImageDraw.Draw(image)
    cyan = (50, 220, 225)
    draw.rectangle((40, 80, 345, 400), outline=cyan, width=3)
    for y in (160, 240, 320):
        draw.line((40, y, 345, y), fill=cyan, width=3)
    draw.line((145, 80, 145, 320), fill=cyan, width=3)
    draw.line((245, 80, 245, 400), fill=cyan, width=3)
    draw.rectangle((388, 112, 565, 379), outline=cyan, width=3)
    target = tmp_path / "grid.png"
    image.save(target)

    regions = RuledTableDetector()(target)
    assert len(regions) == 1
    assert regions[0]["kind"] == "table"
    assert all(abs(actual - expected) < 6 for actual, expected in zip(regions[0]["bbox"], (40, 80, 346, 401)))


def test_validate_latex_allows_system_braces_and_item_labels_but_rejects_broken_delimiters():
    assert validate_latex(r"\{\begin{aligned}V_1'&=-V_1\\ V_2'&=V_2\end{aligned}").valid
    assert validate_latex(r"\{m_1\frac{d^2x}{dt^2}=-k_1 x,").valid
    assert validate_latex(r"\mathrm{i)}x(0)=x_0,y(0)=y_0.").valid
    assert validate_latex(r"\mathrm{i i})\quad F(x,y)=0").valid
    assert validate_latex(r"a) y = x + 1").valid
    # Broken / truly unbalanced delimiters still fail.
    assert not validate_latex(r"\frac{a}{b").valid
    assert not validate_latex(r"(x + 1").valid
    assert not validate_latex(r"\\{x + 1").valid


def test_pdf_span_text_decodes_omx_control_glyphs():
    chars = [
        {"c": "\x00", "origin": (0, 10), "bbox": (0, 0, 4, 10)},
        {"c": "x", "origin": (4, 10), "bbox": (4, 0, 9, 10)},
        {"c": "\x01", "origin": (9, 10), "bbox": (9, 0, 13, 10)},
        {"c": "\x02", "origin": (14, 10), "bbox": (14, 0, 18, 10)},
        {"c": "a", "origin": (18, 10), "bbox": (18, 0, 23, 10)},
        {"c": "\x03", "origin": (23, 10), "bbox": (23, 0, 27, 10)},
    ]
    decoded = _pdf_span_text(
        {"font": "LMMathExtension10-Regula", "size": 10, "chars": chars},
        horizontal=True,
    )
    assert decoded == "(x)[a]"
    assert _encoding_issues(decoded) == []

