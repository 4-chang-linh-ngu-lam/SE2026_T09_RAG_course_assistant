"""Vector-drawn figures and decorative pictures in native PDF extraction."""

from __future__ import annotations

from pathlib import Path

import pytest

fitz = pytest.importorskip("pymupdf")

from idp.backends.native.pdf import extract_pdf_native_pages  # noqa: E402
from idp.pipeline.region_router import DECORATIVE_FIGURE_REASON, RegionAction, RegionRouter  # noqa: E402
from idp.processing.vector_figure import (  # noqa: E402
    attach_labels,
    graft_native_figures,
    vector_figure_boxes,
)


def _graph(page, x0: float, y0: float) -> None:
    """Axes plus a cubic curve, as a maths exercise draws a function graph."""
    page.draw_line((x0, y0 + 100), (x0 + 160, y0 + 100))  # x axis
    page.draw_line((x0 + 40, y0), (x0 + 40, y0 + 130))  # y axis
    page.draw_bezier((x0 + 5, y0 + 125), (x0 + 50, y0 - 40), (x0 + 100, y0 + 160), (x0 + 150, y0 + 10))


def _pdf(tmp_path: Path, build) -> Path:
    doc = fitz.open()
    build(doc)
    path = tmp_path / "doc.pdf"
    doc.save(path)
    doc.close()
    return path


def _drawings(build) -> tuple[list[dict], float, float]:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    build(page)
    return page.get_drawings(), page.rect.width, page.rect.height


def test_a_function_graph_is_a_figure():
    drawings, w, h = _drawings(lambda page: _graph(page, 200, 300))
    boxes = vector_figure_boxes(drawings, w, h)
    assert len(boxes) == 1
    x0, y0, x1, y1 = boxes[0]
    assert x0 <= 205 and y0 <= 300 and x1 >= 360 and y1 >= 425


def test_frames_rules_and_table_grids_are_not_figures():
    def build(page):
        page.draw_rect(fitz.Rect(50, 40, 545, 140))  # title frame
        page.draw_line((60, 200), (300, 200))  # underline
        for i in range(5):  # ruled table
            page.draw_line((60, 300 + 20 * i), (500, 300 + 20 * i))
        for x in (60, 200, 350, 500):
            page.draw_line((x, 300), (x, 380))
        page.draw_line((0, 820), (595, 820))  # page-wide footer rule

    drawings, w, h = _drawings(build)
    assert vector_figure_boxes(drawings, w, h) == []


def test_variation_table_arrows_make_it_a_figure():
    def build(page):
        page.draw_rect(fitz.Rect(60, 200, 530, 330))
        page.draw_line((60, 222), (530, 222))
        page.draw_line((95, 200), (95, 330))
        page.draw_line((120, 320), (200, 240))  # rising arrow
        page.draw_line((220, 240), (300, 310))  # falling arrow

    drawings, w, h = _drawings(build)
    assert len(vector_figure_boxes(drawings, w, h)) == 1


def test_labels_inside_and_beside_the_figure_are_taken_but_answer_options_are_not():
    figure = [200.0, 300.0, 360.0, 430.0]
    texts = [
        {"text": "y", "bbox": [235, 295, 242, 305]},  # at the arrow tip, partly outside
        {"text": "O", "bbox": [228, 402, 236, 412]},
        {"text": "x", "bbox": [362, 396, 369, 406]},  # just right of the x axis
        {"text": "A. 3", "bbox": [210, 436, 230, 446]},  # answer option right below
        {"text": "Câu 5: Cho hàm số y = f(x) xác định trên R", "bbox": [60, 440, 500, 452]},
    ]
    figures, taken = attach_labels([figure], texts)
    assert sorted(taken) == [0, 1, 2]
    assert [label["text"] for label in figures[0]["labels"]] == ["y", "O", "x"]
    assert figures[0]["bbox"][2] >= 369


def test_native_pdf_gets_a_picture_and_its_axis_labels_leave_the_text(tmp_path):
    def build(doc):
        page = doc.new_page(width=595, height=842)
        page.insert_text((60, 280), "Câu 4: Cho hàm số có đồ thị như hình vẽ bên dưới.", fontsize=11)
        _graph(page, 200, 300)
        page.insert_text((235, 298), "y", fontsize=9)
        page.insert_text((230, 412), "O", fontsize=9)
        page.insert_text((60, 470), "A. (0;4)", fontsize=11)

    pages = extract_pdf_native_pages(_pdf(tmp_path, build), tmp_path / "assets")
    blocks = pages[0]["blocks"]
    pictures = [b for b in blocks if b["block_type"] == "Picture"]
    assert len(pictures) == 1
    assert pictures[0]["figure_kind"] == "content"
    assert {label["text"] for label in pictures[0]["visual_labels"]} == {"y", "O"}
    body = " ".join(b.get("text") or "" for b in blocks if b["block_type"] != "Picture")
    assert "Câu 4" in body and "A. (0;4)" in body
    assert all((b.get("text") or "").strip() not in {"y", "O"} for b in blocks if b["block_type"] != "Picture")


def _png(shade: int = 200) -> bytes:
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 60, 60), 0)
    pix.clear_with(shade)
    return pix.tobytes("png")


def test_logo_repeated_on_three_pages_is_decorative_but_a_one_off_picture_is_not(tmp_path):
    logo, photo = _png(200), _png(90)

    def build(doc):
        logo_xref = 0
        for index in range(3):
            page = doc.new_page(width=595, height=842)
            page.insert_text((60, 200), f"Trang {index + 1} nội dung bài học.", fontsize=11)
            if logo_xref:
                page.insert_image(fitz.Rect(480, 70, 540, 130), xref=logo_xref)
            else:
                logo_xref = page.insert_image(fitz.Rect(480, 70, 540, 130), stream=logo)
            if index == 1:
                page.insert_image(fitz.Rect(150, 300, 400, 500), stream=photo)

    path = _pdf(tmp_path, build)
    doc = fitz.open(path)
    xrefs = {img[0] for i in range(3) for img in doc[i].get_images()}
    doc.close()
    assert len(xrefs) == 2  # one shared logo + one photo
    pages = extract_pdf_native_pages(path, tmp_path / "assets")
    kinds = {
        (page["page_number"], tuple(round(v) for v in b["bbox"])): b.get("figure_kind")
        for page in pages for b in page["blocks"] if b["block_type"] == "Picture"
    }
    logos = [k for (_, box), k in kinds.items() if box[0] == 480]
    photos = [k for (_, box), k in kinds.items() if box[0] != 480]
    assert logos == ["decorative"] * 3
    assert photos == [None]


def test_picture_in_the_header_band_is_decorative(tmp_path):
    def build(doc):
        page = doc.new_page(width=595, height=842)
        page.insert_text((60, 200), "Nội dung.", fontsize=11)
        page.insert_image(fitz.Rect(60, 5, 200, 45), stream=_png())

    pages = extract_pdf_native_pages(_pdf(tmp_path, build), tmp_path / "assets")
    pictures = [b for b in pages[0]["blocks"] if b["block_type"] == "Picture"]
    assert [p.get("figure_kind") for p in pictures] == ["decorative"]


def test_native_figures_are_grafted_onto_an_ocr_page_and_take_its_label_lines():
    ocr_blocks = [
        {"block_id": "p0001_b000", "block_type": "Text", "bbox": [60, 270, 500, 284],
         "text": "Câu 4: Cho hàm số có đồ thị như hình vẽ bên dưới."},
        {"block_id": "p0001_b001", "block_type": "Text", "bbox": [236, 330, 244, 340], "text": "k3"},
        {"block_id": "p0001_b002", "block_type": "Text", "bbox": [60, 440, 120, 452], "text": "A. (0;4)"},
    ]
    native = [{"block_id": "p0001_b013", "block_type": "Picture", "bbox": [200, 300, 360, 430],
               "figure_kind": "content", "visual_labels": [{"text": "garbled", "bbox": [0, 0, 1, 1]}],
               "order": 13}]
    out = graft_native_figures(ocr_blocks, native, 1, 595 * 842)
    assert [b["block_id"] for b in out] == ["p0001_b000", "p0001_b002", "p0001_nfig_01"]
    figure = out[-1]
    assert [label["text"] for label in figure["visual_labels"]] == ["k3"]
    assert "order" not in figure


def test_graft_skips_a_figure_the_layout_detector_already_found_and_full_page_images():
    ocr_blocks = [{"block_id": "p0001_lay_002", "block_type": "Picture", "bbox": [195, 295, 365, 435]}]
    native = [
        {"block_id": "a", "block_type": "Picture", "bbox": [200, 300, 360, 430]},
        {"block_id": "b", "block_type": "Picture", "bbox": [0, 0, 595, 842]},
    ]
    assert graft_native_figures(ocr_blocks, native, 1, 595 * 842) == ocr_blocks


def test_header_image_from_the_layout_detector_is_marked_decorative():
    page = {"page_size": [595, 842], "blocks": []}
    tasks = RegionRouter().route_ocr_page_regions(
        page,
        [
            {"kind": "header_image", "bbox": [60, 100, 300, 200], "layout_score": 0.9},
            {"kind": "image", "bbox": [100, 400, 400, 700], "layout_score": 0.9},
        ],
        has_vlm=False,
        image_size=(595, 842),
    )
    figures = [t for t in tasks if t.action == RegionAction.FIGURE_PRESERVE]
    assert len(figures) == 2
    by_top = {round(t.bbox[1]): t for t in figures}
    assert DECORATIVE_FIGURE_REASON in by_top[100].reasons
    assert DECORATIVE_FIGURE_REASON not in by_top[400].reasons


def test_figure_text_box_and_dense_page_guards():
    from idp.processing.vector_figure import MAX_DRAWINGS, is_text_box

    box = [100.0, 100.0, 300.0, 250.0]
    labels = [
        {"text": t, "bbox": [150 + 10 * i, 150, 158 + 10 * i, 160]} for i, t in enumerate(["x", "O", "-2", "f(x)"])
    ]
    prose = [{"text": "Cơ chế hình thành giá chứng khoán", "bbox": [110, 120, 290, 135]},
             {"text": "Giao dịch lô lớn", "bbox": [110, 140, 250, 155]}]
    assert not is_text_box(box, labels)
    assert is_text_box(box, prose)
    many = [{"rect": fitz.Rect(10, 10, 20, 20), "items": []}] * (MAX_DRAWINGS + 1)
    assert vector_figure_boxes(many, 595, 842) == []


def test_text_read_from_a_grafted_raster_image_belongs_to_the_image():
    ocr_blocks = [
        {"block_id": "b0", "block_type": "Text", "bbox": [80, 330, 520, 350], "text": "TỔNG QUAN LỘ TRÌNH KHÓA HỌC"},
        {"block_id": "b1", "block_type": "Text", "bbox": [80, 600, 520, 615], "text": "Câu 9: Trong không gian Oxyz"},
    ]
    raster = {"block_id": "img", "block_type": "Picture", "bbox": [50, 316, 560, 444],
              "asset_paths": ["/run/assets/p0002_img12.png"]}
    vector = {**raster, "asset_paths": []}
    grafted = graft_native_figures(ocr_blocks, [raster], 2, 595 * 842)
    assert [b["block_id"] for b in grafted] == ["b1", "p0002_nfig_01"]
    assert [b["block_id"] for b in graft_native_figures(ocr_blocks, [vector], 2, 595 * 842)] == [
        "b0", "b1", "p0002_nfig_01"
    ]
