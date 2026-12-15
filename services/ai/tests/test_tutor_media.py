from uuid import uuid4

from app.integrations.document_client import ActiveGrant, GrantSnapshot
from app.modules.tutor.media import asks_about_figure, drop_unreadable_media, select_media

DOC, VER = uuid4(), uuid4()
SRC = f"src_{VER.hex[:8]}"


def _snapshot(source_id: str) -> GrantSnapshot:
    grant = ActiveGrant(document_id=DOC, document_version_id=VER, source_id=source_id)
    return GrantSnapshot(class_id=uuid4(), school_id=uuid4(), grants=(grant,))


def _figure(block_id: str, caption: str) -> dict:
    return {
        "document_id": str(DOC),
        "document_version_id": str(VER),
        "block_id": block_id,
        "page": 3,
        "caption": caption,
        "description": "",
    }


def _rendered(quote: str, page: int = 3, source_id: str | None = None, **extra) -> dict:
    cite = {
        "source_id": source_id or SRC,
        "quote": quote,
        "location": {"document_name": "SGK", "page": page},
    }
    return {"status": "answered", "claims": [{"text": "x", "basis": "source", "citations": [cite]}], **extra}


def _index(*figures: dict) -> dict:
    return {VER: {"by_page": {3: list(figures)}}}


def test_caption_in_cited_quote_attaches_without_figure_question():
    snap = _snapshot(SRC)
    figs = _index(_figure("b1", "Hình 2.3. Chu trình Krebs"), _figure("b2", "Hình 2.4. Khác"))
    out = select_media(_rendered("Hình 2.3. Chu trình Krebs diễn ra ở ty thể"), snap, figs, "giải thích quá trình")
    assert [m["block_id"] for m in out] == ["b1"]
    assert out[0]["kind"] == "image" and out[0]["page"] == 3
    assert out[0]["document_version_id"] == str(VER)


def test_figure_question_does_not_add_other_figures_when_one_is_tied():
    snap = _snapshot(SRC)
    figs = _index(_figure("b2", "Hình 2.4. Khác"), _figure("b1", "Hình 2.3. Chu trình Krebs"))
    out = select_media(_rendered("Hình 2.3. Chu trình Krebs"), snap, figs, "Hình vẽ này mô tả gì?")
    assert [m["block_id"] for m in out] == ["b1"]
    assert out[0]["via"] == "caption" and out[0]["claim_indexes"] == [0]


def test_page_fallback_only_for_a_figure_question_on_a_page_with_few_figures():
    snap = _snapshot(SRC)
    two = _index(_figure("b1", ""), _figure("b2", ""))
    out = select_media(_rendered("văn bản"), snap, two, "Đồ thị này có mấy cực trị?")
    assert [m["block_id"] for m in out] == ["b1", "b2"] and {m["via"] for m in out} == {"page"}
    three = _index(_figure("b1", ""), _figure("b2", ""), _figure("b3", ""))
    assert select_media(_rendered("văn bản"), snap, three, "Đồ thị này có mấy cực trị?") == []
    assert select_media(_rendered("văn bản"), snap, two, "Hàm số đồng biến khi nào?") == []


def test_cited_text_that_refers_to_a_figure_attaches_it():
    snap = _snapshot(SRC)
    graph = {**_figure("b7", ""), "anchors": [[100, 160]]}
    other = {**_figure("b8", ""), "anchors": [[400, 420]]}
    rendered = _rendered("Cho hàm số có đồ thị như hình vẽ")
    rendered["claims"][0]["citations"][0]["source_spans"] = [{"source_id": SRC, "start": 120, "end": 150}]
    out = select_media(rendered, snap, _index(other, graph), "giải câu 4")
    assert [(m["block_id"], m["via"]) for m in out] == [("b7", "anchor")]


def test_figure_reading_citation_attaches_its_figure_first():
    snap = _snapshot(SRC)
    graph = {**_figure("b7", "Hình 3"), "anchors": [[100, 160]]}
    caption_fig = _figure("b1", "Hình 2.3. Chu trình Krebs")
    rendered = _rendered("Hình 2.3. Chu trình Krebs")
    rendered["claims"].append({
        "text": "Đồ thị có hai điểm cực trị.",
        "basis": "source",
        "label": "Đọc từ hình (tự động, có thể sai)",
        "citations": [{
            "source_id": SRC,
            "quote": "Đồ thị đi lên, đạt cực đại tại x=-1.",
            "kind": "figure_reading",
            "figure": {"document_version_id": str(VER), "block_id": "b7", "page": 3},
            "source_spans": [{"source_id": SRC, "start": 0, "end": 30, "page": 3,
                              "figure": {"document_version_id": str(VER), "block_id": "b7"}}],
            "location": {"document_name": "SGK", "page": 3},
        }],
    })
    out = select_media(rendered, snap, _index(caption_fig, graph), "hỏi")
    assert [(m["block_id"], m["via"], m["claim_indexes"]) for m in out] == [
        ("b7", "reading", [1]),
        ("b1", "caption", [0]),
    ]


def test_figure_reading_of_another_version_is_ignored():
    snap = _snapshot(SRC)
    rendered = _rendered("x")
    rendered["claims"][0]["citations"][0].update(
        kind="figure_reading", figure={"document_version_id": str(uuid4()), "block_id": "b7"}
    )
    assert select_media(rendered, snap, _index(_figure("b7", "")), "hình") == []


def test_plain_question_and_uncited_caption_attach_nothing():
    snap = _snapshot(SRC)
    figs = _index(_figure("b1", "Hình 2.3. Chu trình Krebs"))
    assert select_media(_rendered("văn bản khác hoàn toàn"), snap, figs, "định nghĩa là gì") == []


def test_figure_on_uncited_page_is_never_attached():
    snap = _snapshot(SRC)
    figs = _index(_figure("b1", "Hình 2.3. Chu trình Krebs"))
    assert select_media(_rendered("Hình 2.3. Chu trình Krebs", page=9), snap, figs, "hình nào") == []


def test_masked_and_refused_and_limit():
    snap = _snapshot(SRC)
    figs = _index(*(_figure(f"b{i}", f"Hình 1.{i}. Cap {i}") for i in range(6)))
    rendered = _rendered("x")
    rendered["claims"][0]["citations"][0]["masked"] = True
    assert select_media(rendered, snap, figs, "hình") == []
    assert select_media(_rendered("x", status="refused"), snap, figs, "hình") == []
    quote = " ".join(f"Hình 1.{i}. Cap {i}" for i in range(6))
    assert len(select_media(_rendered(quote), snap, figs, "hình", limit=2)) == 2
    assert select_media(_rendered(quote), snap, figs, "hình", limit=0) == []


def test_unknown_source_attaches_nothing():
    snap = _snapshot(SRC)
    figs = _index(_figure("b1", "Hình 2.3. Chu trình Krebs"))
    assert select_media(_rendered("Hình 2.3. Chu trình Krebs", source_id="src_other"), snap, figs, "hình") == []


def test_drop_unreadable_media_filters_by_source():
    rendered = {"media": [{"source_id": "a"}, {"source_id": "b"}]}
    drop_unreadable_media(rendered, frozenset({"a"}))
    assert rendered["media"] == [{"source_id": "a"}]
    drop_unreadable_media(rendered, frozenset())
    assert "media" not in rendered


def test_asks_about_figure():
    assert asks_about_figure("Đồ thị này cho biết gì?")
    assert asks_about_figure("Explain the diagram")
    assert not asks_about_figure("Định nghĩa đạo hàm")


def test_unpaged_docx_picture_needs_its_caption_in_the_quote():
    snap = _snapshot(SRC)
    loose = {**_figure("docx-pic", "Hình 5. Sơ đồ tư duy"), "paged": False}
    figs = _index(loose)
    # "on the cited page" means nothing for a DOCX: a figure question alone is not enough.
    assert select_media(_rendered("văn bản khác"), snap, figs, "Hình vẽ này mô tả gì?") == []
    out = select_media(_rendered("Hình 5. Sơ đồ tư duy của bài"), snap, figs, "Hình vẽ này mô tả gì?")
    assert [m["block_id"] for m in out] == ["docx-pic"]
