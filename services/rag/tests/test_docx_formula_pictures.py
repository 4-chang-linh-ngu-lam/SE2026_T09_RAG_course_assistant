"""DOCX pictures that are not figures: OLE equations (MathType) and pictures inside a line."""

from __future__ import annotations

import zipfile
from pathlib import Path

from idp.backends.native import docx as docx_backend
from idp.backends.native.docx import (
    FORMULA_IMAGE_CODE,
    UNAVAILABLE_FORMULA,
    UNAVAILABLE_SYMBOL,
    ast_to_blocks,
    ole_formula_media,
)

_DOC = (
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office"><w:body>'
    '<w:p><w:r><w:t>Tính </w:t></w:r><w:r><w:object><v:shape><v:imagedata r:id="rId5" o:title=""/></v:shape>'
    '<o:OLEObject Type="Embed" ProgID="Equation.DSMT4" r:id="rId6"/></w:object></w:r></w:p>'
    '<w:p><w:r><w:object><v:shape><v:imagedata r:id="rId7"/></v:shape>'
    '<o:OLEObject Type="Embed" ProgID="Equation.3" r:id="rId8"/></w:object></w:r></w:p>'
    '<w:p><w:r><w:object><v:shape><v:imagedata r:id="rId9"/></v:shape>'
    '<o:OLEObject Type="Embed" ProgID="Visio.Drawing.15" r:id="rId10"/></w:object></w:r></w:p>'
    "</w:body></w:document>"
)
_RELS = (
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId5" Type="image" Target="media/image1.wmf"/>'
    '<Relationship Id="rId6" Type="oleObject" Target="embeddings/oleObject1.bin"/>'
    '<Relationship Id="rId7" Target="media/image2.wmf" Type="image"/>'
    '<Relationship Id="rId8" Type="oleObject" Target="embeddings/oleObject2.bin"/>'
    '<Relationship Id="rId9" Type="image" Target="media/image3.emf"/>'
    '<Relationship Id="rId10" Type="oleObject" Target="embeddings/oleObject3.bin"/>'
    "</Relationships>"
)


def _docx(tmp_path: Path) -> Path:
    path = tmp_path / "de.docx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", _DOC)
        z.writestr("word/_rels/document.xml.rels", _RELS)
    return path


def test_ole_equation_previews_are_found_by_progid_and_other_ole_objects_are_not(tmp_path):
    assert ole_formula_media(_docx(tmp_path)) == {"image1.wmf", "image2.wmf"}


def test_ole_equations_alone_do_not_mark_the_docx_unsupported(tmp_path):
    from idp.backends.native.docx import docx_source_audit

    audit = docx_source_audit(_docx(tmp_path))
    assert audit["ole_objects"] == 3 and audit["ole_equations"] == 2
    assert audit["unsupported_parts"] == [{"part": "ole_objects", "count": 1}]  # only the Visio drawing


def test_a_broken_file_gives_no_formula_media(tmp_path):
    bad = tmp_path / "bad.docx"
    bad.write_bytes(b"not a zip")
    assert ole_formula_media(bad) == frozenset()


def _image(target: str, *, height: str | None = None) -> dict:
    attrs = [["height", height]] if height else []
    return {"t": "Image", "c": [["", [], attrs], [], [target, ""]]}


def _para(*inlines) -> dict:
    nodes = []
    for item in inlines:
        nodes.append({"t": "Str", "c": item} if isinstance(item, str) else item)
    return {"t": "Para", "c": nodes}


def _blocks(tmp_path: Path, ast: list[dict], formula_media: set[str] | frozenset[str] = frozenset()) -> list[dict]:
    assets = tmp_path / "assets"
    (assets / "media").mkdir(parents=True)
    for name in ("image1.wmf", "image2.wmf", "image3.png", "image4.png"):
        (assets / "media" / name).write_bytes(b"x")
    token = docx_backend._FORMULA_MEDIA.set(frozenset(formula_media))
    try:
        return ast_to_blocks(ast, assets)
    finally:
        docx_backend._FORMULA_MEDIA.reset(token)


def test_inline_mathtype_formula_leaves_a_marker_in_the_sentence_not_a_figure(tmp_path):
    blocks = _blocks(
        tmp_path,
        [_para("Câu 1: Tính tích phân ", _image("media/image1.wmf"), " bằng bao nhiêu?")],
        {"image1.wmf"},
    )
    assert [b["block_type"] for b in blocks] == ["Text"]
    text = blocks[0]
    assert text["text"] == f"Câu 1: Tính tích phân {UNAVAILABLE_FORMULA} bằng bao nhiêu?"
    assert UNAVAILABLE_FORMULA in text["markdown"] and "![" not in text["markdown"]
    flags = text["review_flags"]
    assert [(f["code"], f["severity"]) for f in flags] == [(FORMULA_IMAGE_CODE, "info")]  # info: not held


def test_formula_only_paragraph_keeps_its_place_as_a_marker(tmp_path):
    blocks = _blocks(tmp_path, [_para(_image("media/image2.wmf"))], {"image2.wmf"})
    assert [b["block_type"] for b in blocks] == ["Text"]
    gap = blocks[0]
    assert gap["text"] == UNAVAILABLE_FORMULA
    assert gap["asset_paths"] and gap["asset_paths"][0].endswith("image2.wmf")  # reviewers still see it
    assert [(f["code"], f["severity"]) for f in gap["review_flags"]] == [(FORMULA_IMAGE_CODE, "info")]


def test_lone_small_picture_is_dropped(tmp_path):
    assert _blocks(tmp_path, [_para(_image("media/image3.png", height="0.2in"))]) == []


def test_small_picture_inside_a_sentence_is_a_symbol_and_a_real_picture_stays_a_figure(tmp_path):
    blocks = _blocks(tmp_path, [
        _para("Điện trở ", _image("media/image3.png", height="0.18in"), " mắc nối tiếp."),
        _para("Câu 2: Cho hàm số có đồ thị như hình vẽ bên dưới."),
        _para(_image("media/image4.png", height="2.1in")),
    ])
    assert [b["block_type"] for b in blocks] == ["Text", "Text", "Picture"]
    assert blocks[0]["text"] == f"Điện trở {UNAVAILABLE_SYMBOL} mắc nối tiếp."
    assert blocks[2]["asset_paths"][0].endswith("image4.png")


def test_formula_pictures_are_never_offered_as_figures_by_the_projection(tmp_path):
    from idp.canonical.projection import canonical_to_markdown

    blocks = _blocks(
        tmp_path,
        [_para("Tính ", _image("media/image1.wmf"), "."), _para(_image("media/image2.wmf"))],
        {"image1.wmf", "image2.wmf"},
    )
    assert not any(b["block_type"] == "Picture" for b in blocks)
    artifact = {"pages": [{"page_number": 1, "blocks": [
        {**b, "type": b["block_type"]} for b in blocks
    ]}]}
    text, _ = canonical_to_markdown(artifact)
    assert text.count("công thức") == 2


def test_ole_object_scan_matches_elements_and_stays_linear():
    import time

    xml = (
        '<w:p><w:object w:dxaOrig="1"><v:imagedata r:id="rId5"/></w:object>'
        "<w:objectEmbed/><w:object>x</w:object><w:object>unclosed"
    )
    assert list(docx_backend._ole_objects(xml)) == [
        '<w:object w:dxaOrig="1"><v:imagedata r:id="rId5"/></w:object>',
        "<w:object>x</w:object>",
    ]
    crafted = "<w:object>" * 200_000  # 2 MB of unclosed tags; the old regex took minutes
    started = time.monotonic()
    assert list(docx_backend._ole_objects(crafted)) == []
    assert time.monotonic() - started < 1.0
