"""A PPTX chart is read from its stored data as an exact table (no model, no estimate)."""
import pytest

pptx = pytest.importorskip("pptx")

from pptx.chart.data import CategoryChartData, XyChartData
from pptx.enum.chart import XL_CHART_TYPE
from pptx.util import Inches

from idp.backends.native import spreadsheets_slides
from idp.backends.native.spreadsheets_slides import pptx_pages
from rag.indexing.canonical_text import canonical_to_markdown


def _deck(tmp_path, build):
    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide.shapes.title.text = "Số liệu thí nghiệm"
    build(slide)
    path = tmp_path / "deck.pptx"
    presentation.save(path)
    return path


def _blocks(path, tmp_path):
    return [b for page in pptx_pages(path, tmp_path / "assets", "general") for b in page["blocks"]]


def test_category_chart_becomes_title_and_exact_table(tmp_path):
    def build(slide):
        data = CategoryChartData()
        data.categories = ["Lớp 10A", "Lớp 10B", "Lớp 10C"]
        data.add_series("Giỏi", (12, 9.5, 15))
        data.add_series("Khá", (20, 22, None))
        shape = slide.shapes.add_chart(
            XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(1.5), Inches(6), Inches(4), data
        )
        shape.chart.has_title = True
        shape.chart.chart_title.text_frame.text = "Xếp loại học lực"

    blocks = _blocks(_deck(tmp_path, build), tmp_path)
    kinds = [b["block_type"] for b in blocks]
    assert kinds == ["SectionHeader", "Text", "Table"]
    assert blocks[1]["text"] == "Xếp loại học lực"
    table = blocks[2]
    assert "CHART_NOT_EXTRACTED" not in str(table["review_flags"])
    assert table["table_html"].count("<tr>") == 4
    for cell in ("Lớp 10B", "Giỏi", "9.5", "15", "22"):
        assert f"<td>{cell}</td>" in table["table_html"]
    markdown, _ = canonical_to_markdown({"pages": [{"page_number": 1, "blocks": blocks}]})
    assert "| Lớp 10A | 12 | 20 |" in markdown
    assert "| Lớp 10C | 15 |  |" in markdown


def test_xy_chart_keeps_x_values(tmp_path):
    def build(slide):
        data = XyChartData()
        series = data.add_series("y = 2x")
        for x in (0, 1, 2, 3):
            series.add_data_point(x, 2 * x)
        slide.shapes.add_chart(XL_CHART_TYPE.XY_SCATTER, Inches(1), Inches(1.5), Inches(6), Inches(4), data)

    blocks = _blocks(_deck(tmp_path, build), tmp_path)
    # Untitled chart: only the table, no invented label such as the shape name "Chart 3".
    assert [b["block_type"] for b in blocks] == ["SectionHeader", "Table"]
    assert not any("Chart" in (b.get("text") or "") for b in blocks)
    table = blocks[1]
    assert table["table_html"].count("<tr>") == 5
    assert "<td>3</td><td>6</td>" in table["table_html"]


def test_oversized_chart_is_truncated_and_flagged(tmp_path, monkeypatch):
    monkeypatch.setattr(spreadsheets_slides, "MAX_CHART_CATEGORIES", 3)

    def build(slide):
        data = CategoryChartData()
        data.categories = list("ABCDEF")
        data.add_series("S", range(6))
        slide.shapes.add_chart(XL_CHART_TYPE.LINE, Inches(1), Inches(1.5), Inches(6), Inches(4), data)

    table = next(b for b in _blocks(_deck(tmp_path, build), tmp_path) if b["block_type"] == "Table")
    assert table["table_html"].count("<tr>") == 4
    assert [f["code"] for f in table["review_flags"]] == ["TABLE_TRUNCATED"]


def test_unreadable_chart_keeps_the_review_flag(tmp_path, monkeypatch):
    def broken(*_args, **_kwargs):
        raise ValueError("no data")

    monkeypatch.setattr(spreadsheets_slides, "_chart_rows", broken)

    def build(slide):
        data = CategoryChartData()
        data.categories = ["A"]
        data.add_series("S", (1,))
        slide.shapes.add_chart(XL_CHART_TYPE.PIE, Inches(1), Inches(1.5), Inches(6), Inches(4), data)

    blocks = _blocks(_deck(tmp_path, build), tmp_path)
    assert [f["code"] for b in blocks for f in b["review_flags"]] == ["CHART_NOT_EXTRACTED"]


def test_chart_title_is_not_taken_as_the_caption_of_a_picture_before_it(tmp_path):
    import io

    from PIL import Image

    def build(slide):
        picture = io.BytesIO()
        Image.new("RGB", (200, 120), (10, 120, 30)).save(picture, format="PNG")
        picture.seek(0)
        slide.shapes.add_picture(picture, Inches(0.5), Inches(1.5), Inches(3), Inches(2))
        data = CategoryChartData()
        data.categories = ["A", "B"]
        data.add_series("S", (1, 2))
        shape = slide.shapes.add_chart(
            XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(4), Inches(1.5), Inches(4), Inches(3), data
        )
        shape.chart.has_title = True
        shape.chart.chart_title.text_frame.text = "Sản lượng"

    blocks = _blocks(_deck(tmp_path, build), tmp_path)
    picture = next(b for b in blocks if b["block_type"] == "Picture")
    markdown, page_ranges = canonical_to_markdown({"pages": [{"page_number": 1, "blocks": blocks}]})
    title_entry = next(b for b in page_ranges[0]["blocks"] if markdown[b["start"]:b["end"]] == "Sản lượng")
    assert title_entry["block_id"] != picture["block_id"]
