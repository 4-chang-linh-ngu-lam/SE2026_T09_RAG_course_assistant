"""Native PDF images: one asset file per image for the whole document."""

from __future__ import annotations

import io

import pytest

fitz = pytest.importorskip("pymupdf")
Image = pytest.importorskip("PIL.Image")

from idp.backends.native.pdf import extract_pdf_native_pages  # noqa: E402


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 20), (200, 30, 30)).save(buf, format="PNG")
    return buf.getvalue()


def test_logo_on_every_page_is_written_once_and_marked_decorative(tmp_path):
    doc = fitz.open()
    logo = _png()
    xref = None
    for i in range(4):
        page = doc.new_page(width=400, height=600)
        page.insert_text((50, 300), f"Trang {i + 1}: nội dung bài học.", fontsize=12)
        rect = fitz.Rect(20, 20, 80, 50)
        if xref is None:
            xref = page.insert_image(rect, stream=logo)
        else:
            page.insert_image(rect, xref=xref)
    pdf = tmp_path / "logo.pdf"
    doc.save(pdf)
    doc.close()

    assets = tmp_path / "out" / "assets"
    pages = extract_pdf_native_pages(pdf, assets, tables="off")
    files = sorted(p.name for p in assets.glob("*_img*"))
    assert len(files) == 1, files
    pictures = [b for page in pages for b in page["blocks"] if b["block_type"] == "Picture"]
    assert len(pictures) == 4
    assert {b["asset_paths"][0] for b in pictures} == {str(assets / files[0])}
    assert all(b.get("figure_kind") == "decorative" for b in pictures)


def test_image_asset_index_scans_once_and_keeps_first_page_file(tmp_path):
    from idp.backends.native.pdf import _image_asset_index

    assets = tmp_path / "assets"
    assert _image_asset_index(assets) == {}
    assets.mkdir()
    for name in ("p0003_img12.png", "p0001_img12.png", "p0002_img123.jpeg", "page.json"):
        (assets / name).write_bytes(b"x")
    index = _image_asset_index(assets)
    assert index == {12: assets / "p0001_img12.png", 123: assets / "p0002_img123.jpeg"}
