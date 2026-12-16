"""Figure captions are projected under the figure's block id (retrievable, citable, never invented)."""
from rag.indexing.canonical_text import (
    PROJECTION_VERSION,
    canonical_to_markdown,
    locate_spans_in_canonical,
)


def _canonical(*blocks, page=2):
    return {"schema_version": "idp-canonical-1", "pages": [{"page_number": page, "blocks": list(blocks)}]}


def _text(block_id, text, kind="Text", **extra):
    return {"block_id": block_id, "type": kind, "text": text, "markdown": text, **extra}


def _figure(block_id, bbox=(50, 100, 350, 300), **extra):
    return {"block_id": block_id, "type": "Picture", "bbox": list(bbox) if bbox else None, **extra}


def _locate(artifact, needle):
    markdown, _ = canonical_to_markdown(artifact)
    start = markdown.index(needle)
    return markdown, locate_spans_in_canonical(artifact, [(start, start + len(needle))], include_block=True)


def test_projection_version_marks_the_figure_caption_change():
    assert PROJECTION_VERSION == "idp-canonical-projection-4"


def test_caption_below_the_figure_is_cited_as_the_figure():
    artifact = _canonical(
        _text("t1", "Đồ thị hàm số bậc ba như sau."),
        _figure("fig-1"),
        _text("cap-1", "Hình 2.3. Đồ thị hàm số y = x^3 - 3x", "Caption"),
        _text("t2", "Từ đồ thị ta thấy hàm số có hai cực trị."),
    )
    markdown, location = _locate(artifact, "Hình 2.3. Đồ thị")
    assert markdown.count("Hình 2.3.") == 1
    assert markdown.index("Đồ thị hàm số bậc ba") < markdown.index("Hình 2.3.") < markdown.index("hai cực trị")
    assert location["block_id"] == "fig-1" and location["bbox"] == [50, 100, 350, 300]
    assert location["page"] == 2


def test_caption_above_the_figure_is_not_duplicated_or_reordered():
    artifact = _canonical(
        _text("cap-1", "Hình 1. Sơ đồ mạch điện", "Caption"),
        _figure("fig-1"),
        _text("t2", "Mạch gồm hai điện trở mắc nối tiếp."),
    )
    markdown, location = _locate(artifact, "Hình 1. Sơ đồ")
    assert markdown.startswith("Hình 1. Sơ đồ mạch điện")
    assert markdown.count("Hình 1.") == 1
    assert location["block_id"] == "fig-1"


def test_each_figure_takes_its_own_caption_when_captions_sit_above():
    artifact = _canonical(
        _text("c1", "Hình 1. Mạch nối tiếp", "Caption"),
        _figure("f1"),
        _text("c2", "Hình 2. Mạch song song", "Caption"),
        _figure("f2", bbox=(50, 400, 350, 600)),
    )
    _, first = _locate(artifact, "Hình 1. Mạch")
    _, second = _locate(artifact, "Hình 2. Mạch")
    assert first["block_id"] == "f1"
    assert second["block_id"] == "f2"


def test_each_figure_takes_its_own_caption_when_captions_sit_below():
    artifact = _canonical(
        _figure("f1"),
        _text("c1", "Hình 1. Mạch nối tiếp", "Caption"),
        _figure("f2", bbox=(50, 400, 350, 600)),
        _text("c2", "Hình 2. Mạch song song", "Caption"),
    )
    _, first = _locate(artifact, "Hình 1. Mạch")
    _, second = _locate(artifact, "Hình 2. Mạch")
    assert (first["block_id"], second["block_id"]) == ("f1", "f2")


def test_own_caption_of_an_office_figure_is_kept_but_alt_text_is_not():
    captioned = _figure("fig-1", bbox=None, text="Hình 3.1. Chu trình nước", asset_paths=["/w/assets/media/image1.png"])
    alt_only = _figure("fig-2", bbox=None, text="image2.png", asset_paths=["/w/assets/media/image2.png"])
    markdown, location = _locate(_canonical(captioned, alt_only), "Hình 3.1. Chu trình nước")
    assert location["block_id"] == "fig-1"
    assert "image2.png" not in markdown


def test_uncaptioned_figure_adds_no_text():
    artifact = _canonical(_text("t1", "Xét hàm số sau."), _figure("fig-1"), _text("t2", "Tính đạo hàm."))
    markdown, _ = canonical_to_markdown(artifact)
    assert markdown == "Xét hàm số sau.\n\nTính đạo hàm."


def test_decorative_small_held_and_unservable_figures_do_not_take_captions():
    cap = _text("cap", "Hình 1. Logo trường", "Caption")
    for figure in (
        _figure("icon", bbox=(10, 10, 20, 20)),
        _figure("deco", figure_kind="decorative"),
        _figure("held", held=True),
        _figure("excluded", excluded_from_content=True),
        _figure("no-image", bbox=None),
    ):
        markdown, location = _locate(_canonical(figure, cap), "Hình 1. Logo")
        assert location.get("block_id") == "cap", figure["block_id"]
        assert markdown == "Hình 1. Logo trường"


def test_a_held_caption_is_not_absorbed_into_the_figure():
    held = _text("cap", "Hình 1. Đọc chưa chắc", "Caption", held=True, hold_reasons=["LOW_CONFIDENCE"])
    markdown, _ = canonical_to_markdown(_canonical(_figure("fig-1"), held))
    assert "Đọc chưa chắc" not in markdown
    assert "chưa dùng được" in markdown


def test_ordinary_text_that_is_not_a_caption_stays_in_place():
    artifact = _canonical(_figure("fig-1"), _text("t1", "Theo hình trên, hàm số đồng biến."))
    markdown, location = _locate(artifact, "Theo hình trên")
    assert location["block_id"] == "t1"
    assert markdown == "Theo hình trên, hàm số đồng biến."


def test_a_table_caption_is_not_taken_by_a_figure():
    artifact = _canonical(_figure("fig-1"), _text("cap", "Bảng 2.1. Số liệu", "Caption"))
    _, location = _locate(artifact, "Bảng 2.1. Số liệu")
    assert location["block_id"] == "cap"


def _blocks(artifact):
    _, page_ranges = canonical_to_markdown(artifact)
    return {b.get("block_id"): b for entry in page_ranges for b in entry["blocks"]}


def _pages(*pages):
    return {
        "schema_version": "idp-canonical-1",
        "pages": [{"page_number": number, "blocks": list(blocks)} for number, blocks in pages],
    }


def test_caption_the_idp_attached_to_the_figure_is_projected_once():
    artifact = _canonical(
        _figure("fig-1", order=3, caption="Hình 4. Lực ma sát", caption_block_order=4),
        _text("cap-1", "Hình 4. Lực ma sát", "Caption", order=4),
    )
    markdown, location = _locate(artifact, "Hình 4. Lực ma sát")
    assert markdown == "Hình 4. Lực ma sát"
    assert location["block_id"] == "fig-1"


def test_unnumbered_layout_caption_next_to_a_figure_is_its_caption():
    artifact = _canonical(
        _figure("fig-1"),
        _text("cap-1", "Đồ thị của hàm số y = f(x)", "Caption"),
    )
    _, location = _locate(artifact, "Đồ thị của hàm số")
    assert location["block_id"] == "fig-1"


def test_attached_caption_with_a_held_source_is_not_leaked():
    artifact = _canonical(
        _figure("fig-1", caption="Hình 4. Chưa chắc", caption_block_order=2),
        _text("cap", "Hình 4. Chưa chắc", "Caption", order=2, held=True, hold_reasons=["LOW_CONFIDENCE"]),
    )
    markdown, _ = canonical_to_markdown(artifact)
    assert "Chưa chắc" not in markdown


def test_attached_caption_that_is_not_printed_text_is_ignored():
    # e.g. a label written by a model: no block carries it and it is not a numbered caption.
    markdown, _ = canonical_to_markdown(_canonical(_figure("fig-1", caption="Chu trình nước")))
    assert markdown == ""


def test_caption_entry_carries_the_figure_label():
    artifact = _canonical(_figure("fig-1"), _text("cap", "Hình 2.3. Đồ thị", "Caption"))
    entry = _blocks(artifact)["fig-1"]
    assert entry["figure_caption"] is True and entry["figure_label"] == "hình 2.3"


def test_exercise_text_points_at_its_uncaptioned_figure():
    with_figure = _canonical(
        _text("q1", "Câu 3. Cho hàm số y = f(x) có đồ thị như hình bên."),
        _figure("fig-1"),
        _text("q2", "Số nghiệm của phương trình f(x) = 1 là"),
    )
    blocks = _blocks(with_figure)
    assert blocks["q1"]["figure_refs"] == ["fig-1"]
    assert "figure_refs" not in blocks["q2"]
    # The links are metadata only: the projected text is what it was without them.
    plain = _canonical(
        _text("q1", "Câu 3. Cho hàm số y = f(x) có đồ thị như hình bên."),
        _text("q2", "Số nghiệm của phương trình f(x) = 1 là"),
    )
    assert canonical_to_markdown(with_figure)[0] == canonical_to_markdown(plain)[0]


def test_deictic_reference_prefers_the_next_figure_then_the_previous():
    blocks = _blocks(_canonical(
        _figure("f1"), _text("a", "Quan sát hình vẽ và trả lời."), _figure("f2", bbox=(50, 400, 350, 600)),
        _text("b", "Dựa vào hình trên, hãy cho biết."),
    ))
    assert blocks["a"]["figure_refs"] == ["f2"]
    assert blocks["b"]["figure_refs"] == ["f2"]


def test_label_reference_links_across_pages_to_the_nearest_figure_with_that_label():
    artifact = _pages(
        (2, [_figure("early"), _text("c1", "Hình 1. Con lắc đơn", "Caption")]),
        (5, [_text("t", "Như đã thấy ở Hình 1, chu kì không đổi.")]),
        (6, [_figure("late"), _text("c2", "Hình 1. Lò xo", "Caption"), _text("u", "Xem Hình 1 để so sánh.")]),
        (20, [_text("far", "Nhắc lại Hình 1.")]),
    )
    blocks = _blocks(artifact)
    assert blocks["t"]["figure_refs"] == ["late"]
    assert blocks["u"]["figure_refs"] == ["late"]
    assert "figure_refs" not in blocks["far"]


def test_equally_near_labels_are_ambiguous_and_link_nothing():
    artifact = _pages(
        (2, [_figure("a"), _text("c1", "Hình 1. A", "Caption")]),
        (4, [_figure("b"), _text("c2", "Hình 1. B", "Caption")]),
        (3, [_text("t", "Xem Hình 1.")]),
    )
    assert "figure_refs" not in _blocks(artifact)["t"]


def test_deictic_reference_does_not_reach_a_figure_many_blocks_away():
    # A DOCX is one "page": "như hình vẽ" in exercise 1 must not link the picture of exercise 9.
    filler = [_text(f"t{i}", f"Câu {i}: Tính giá trị biểu thức số {i}.") for i in range(10)]
    blocks = _blocks(_canonical(
        _text("q", "Câu 1: Cho hàm số có đồ thị như hình vẽ."),
        *filler,
        _figure("far", bbox=None, asset_paths=["assets/image9.png"]),
    ))
    assert "figure_refs" not in blocks["q"]


def test_deictic_reference_takes_the_figure_beside_the_text_when_positions_are_known():
    # Two-column layout: the figure "bên" the exercise is the one level with it, not the next in order.
    blocks = _blocks(_canonical(
        _text("q", "Quan sát hình bên và cho biết số nghiệm.", bbox=[40, 100, 280, 140]),
        _figure("below", bbox=(40, 500, 280, 700)),
        _figure("beside", bbox=(300, 90, 550, 260)),
    ))
    assert blocks["q"]["figure_refs"] == ["beside"]


def _labels(*texts):
    return [{"text": t, "bbox": [60, 110, 80, 120]} for t in texts]


def test_printed_figure_labels_are_projected_under_the_figure_after_its_caption():
    artifact = _canonical(
        _figure("fig-1", visual_labels=_labels("R1", "R2", "U = 12 V", "R2"), source="pymupdf"),
        _text("cap-1", "Hình 3. Mạch điện nối tiếp", "Caption"),
    )
    markdown, location = _locate(artifact, "R1 · R2 · U = 12 V")
    assert markdown.index("Hình 3.") < markdown.index("R1 · R2")
    assert location["block_id"] == "fig-1"
    _, ranges = canonical_to_markdown(artifact)
    entries = [b for r in ranges for b in r.get("blocks") or [] if b.get("figure_text")]
    assert entries and entries[0]["block_id"] == "fig-1"


def test_uncaptioned_figure_labels_are_projected_but_noise_and_ungated_ocr_are_not():
    markdown, location = _locate(_canonical(_figure("fig-2", visual_labels=_labels("Lực F", "P"))), "Lực F")
    assert location["block_id"] == "fig-2"
    # Bare symbols only: nothing a query could match.
    assert canonical_to_markdown(_canonical(_figure("fig-3", visual_labels=_labels("O", "x"))))[0] == ""
    # The layout detector's own OCR labels have passed no gate.
    ungated = _figure("fig-4", visual_labels=_labels("Lực F", "Pháp tuyến"), source="layout_figure")
    assert canonical_to_markdown(_canonical(ungated))[0] == ""
    # Machine descriptions are never source text (C7).
    described = _figure("fig-5", description="Đồ thị parabol", visual_facts={"kind": "plot"})
    assert canonical_to_markdown(_canonical(described))[0] == ""
    # Decorative pictures stay silent.
    logo = _figure("fig-6", visual_labels=_labels("Nhà xuất bản"), figure_kind="decorative")
    assert canonical_to_markdown(_canonical(logo))[0] == ""
