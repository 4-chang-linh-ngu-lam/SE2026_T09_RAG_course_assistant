"""The span locator must project Canonical exactly like the AI index builder.

The AI service indexes ``services/rag/indexing/canonical_text.py`` output and
sends back character spans; this service resolves them with its own copy of
the projection. Any drift moves citations to the wrong page or section.
"""

import importlib.util
from pathlib import Path

import pytest

from app.modules.versions import projection as document_projection
from app.modules.versions.projection import locate_spans_in_canonical

RAG_PROJECTION = Path(__file__).resolve().parents[2] / "rag" / "indexing" / "canonical_text.py"


def _rag_projection():
    if not RAG_PROJECTION.is_file():
        pytest.skip("services/rag is not checked out next to services/document")
    spec = importlib.util.spec_from_file_location("rag_canonical_text_parity", RAG_PROJECTION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _block(text, kind="Text", **extra):
    return {"type": kind, "text": text, **extra}


SOFT = {"held": True, "hold_reasons": ["LOW_CONFIDENCE", "UNVERIFIED_SOURCE"]}
FIXTURES = [
    {"pages": [{"page_number": 1, "blocks": [
        _block("Chương 1", "SectionHeader", held=False),
        _block("2. CÁC TÍNH CHẤT CỦA PHÉP NHÂN VECTƠ", "SectionHeader", **SOFT),
        _block("Vói hai vẹcto đ, b ta luôn có:", **SOFT),
        _block("k(\\vec{a}+\\vec{b})=k\\vec{a}+k\\vec{b}", "Equation", held=False),
    ]}, {"page_number": 2, "blocks": [
        _block("Mục giữ không có thân", "SectionHeader", **SOFT),
        _block("Mục kế", "SectionHeader", held=False),
        _block("Nội dung trang hai.", held=False),
        _block("x^{2", "SectionHeader", held=True, hold_reasons=["LATEX_INVALID"]),
        _block("Đoạn sau tiêu đề lỗi.", held=False),
        _block("Hình 1", "Picture"),
    ]}]},
    {"reader_pages": [{"page_number": 3, "paragraphs": ["Một.", "Hai."]}]},
    # Structured Markdown: delimited formula, GFM table, plain and spanned HTML.
    {"pages": [{"page_number": 4, "blocks": [
        _block("Mục công thức", "SectionHeader"),
        _block("N(t) = N_{0}e^{-kt}", "Equation", markdown="$$\nN(t) = N_{0}e^{-kt}\n$$"),
        _block("| Năm | Số thỏ | | --- | --- | | 1900 | 30 |", "Table",
               markdown="| Năm | Số thỏ |\n| --- | --- |\n| 1900 | 30 |"),
        _block("Bài 1 | 5 Bài 2 | 12", "Table",
               markdown="<table><tr><td>Bài 1</td><td>5</td></tr><tr><td>Bài 2</td><td>12</td></tr></table>"),
    ]}, {"page_number": 5, "blocks": [
        _block("A B 1", "Table",
               markdown='<table><tr><td rowspan="2">A</td><td>B</td></tr><tr><td>1</td></tr></table>'),
        _block("x = 1", "Equation", markdown="x = 1"),
    ]}]},
    {"pages": [{"page_number": 6, "blocks": [
        _block("Hệ phương trình", "Title", block_id="title-6", bbox=[10, 10, 300, 40]),
        _block("Biến đổi đại số", "SectionHeader", heading_level=3, block_id="h3-6", bbox=[10, 50, 300, 80]),
        _block("a = b", "Equation", markdown="\\begin{align}\na &= b\\\\\nc &= d\n\\end{align}",
               block_id="eq-6", bbox=[10, 90, 300, 140]),
    ]}]},
]


def test_structured_blocks_project_their_markdown():
    rag = _rag_projection()
    text, _ = rag.canonical_to_markdown(FIXTURES[2])
    assert "$$\nN(t) = N_{0}e^{-kt}\n$$" in text
    assert "| Năm | Số thỏ |\n| --- | --- |\n| 1900 | 30 |" in text
    assert "| Bài 1 | 5 |\n| --- | --- |\n| Bài 2 | 12 |" in text
    # ISS-07: merged cells are expanded into every slot they cover (GFM rows stay aligned).
    assert "| A | B |\n| --- | --- |\n| A | 1 |" in text and "rowspan" not in text
    assert text.endswith("x = 1")  # undelimited Markdown keeps the text
    nested_text, _ = rag.canonical_to_markdown(FIXTURES[3])
    assert "# Hệ phương trình" in nested_text
    assert "### Biến đổi đại số" in nested_text
    assert "\\begin{align}\na &= b\\\\\nc &= d\n\\end{align}" in nested_text


@pytest.mark.parametrize("artifact", FIXTURES)
def test_document_locator_matches_rag_projection(artifact):
    rag = _rag_projection()
    text, ranges = rag.canonical_to_markdown(artifact)
    assert ranges
    starts = sorted({0, *(r["start"] for r in ranges), *(s["start"] for r in ranges for s in r["sections"]),
                     *(i + 2 for i in range(len(text) - 1) if text[i:i + 2] == "\n\n")})
    for start in starts:
        span = [(start, min(len(text), start + 3))]
        assert locate_spans_in_canonical(artifact, span) == rag.locate_spans_in_canonical(artifact, span)
        assert (
            locate_spans_in_canonical(artifact, span, include_block=True)
            == rag.locate_spans_in_canonical(artifact, span, include_block=True)
        )


def test_include_block_returns_block_id_and_bbox_when_requested():
    artifact = FIXTURES[3]
    rag = _rag_projection()
    text, _ = rag.canonical_to_markdown(artifact)
    pos = text.index("a &= b")
    span = [(pos, pos + 6)]
    assert locate_spans_in_canonical(artifact, span) == {"page": 6, "section": "Biến đổi đại số"}
    assert locate_spans_in_canonical(artifact, span, include_block=True) == {
        "page": 6,
        "section": "Biến đổi đại số",
        "block_id": "eq-6",
        "bbox": [10, 90, 300, 140],
    }
    assert (
        locate_spans_in_canonical(artifact, span, include_block=True)
        == rag.locate_spans_in_canonical(artifact, span, include_block=True)
    )


def test_held_heading_context_is_located_as_section():
    artifact = FIXTURES[0]
    rag = _rag_projection()
    text, _ = rag.canonical_to_markdown(artifact)
    formula = text.index("k(\\vec{a}")
    location = locate_spans_in_canonical(artifact, [(formula, formula + 5)])
    assert location == {"page": 1, "section": "2. CÁC TÍNH CHẤT CỦA PHÉP NHÂN VECTƠ"}
    assert "Vói" not in text and "Mục giữ không có thân" not in text and "x^{2" not in text


def test_document_and_ai_load_one_projection_file():
    """ISS-16: both services run the same idp/canonical/projection.py, not two copies."""
    shared = RAG_PROJECTION.parents[1] / "idp" / "canonical" / "projection.py"
    if not shared.is_file():
        pytest.skip("services/rag is not checked out next to services/document")
    loaded = Path(document_projection._projection.__file__).resolve()
    assert loaded == shared.resolve()
    rag = _rag_projection()
    assert rag.canonical_to_markdown is document_projection.canonical_to_markdown
    assert rag.locate_spans_in_canonical is document_projection.locate_spans_in_canonical
