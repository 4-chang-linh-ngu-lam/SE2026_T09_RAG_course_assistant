"""Layout partition, coverage and cross-engine number checks.

Cases come from SGK Toán 10 (Kết nối tri thức) pages 23 and 86 in the 02/12 layout run:
PP-DocLayoutV3 (policy v3_vl16) returns a paragraph box together with its line boxes,
puts formula boxes inside table cells, and scores the "b)" half of an answer row 0.23,
below the 0.3 threshold.
"""

from __future__ import annotations

from idp.backends.layout import _layout_order
from idp.config import RouterConfig
from idp.evidence.cross_read import formula_agreement, line_confidence, numeric_disagreements, word_probs
from idp.evidence.vl_fusion import fuse_vl_regions
from idp.pipeline.region_router import RegionAction, RegionRouter


def _line(block_id, bbox, text, confidence=0.95, block_type="Text"):
    return {"block_id": block_id, "block_type": block_type, "bbox": list(bbox), "text": text, "confidence": confidence}


def _route(blocks, layout, mode="selective"):
    page = {"page_id": 1, "page_size": [800, 1100], "blocks": blocks}
    router = RegionRouter(RouterConfig(vlm_mode=mode))
    return router.route_ocr_page_regions(page, layout, has_vlm=True, image_size=(800, 1100))


def _owners(tasks, block_id):
    return [t for t in tasks if block_id in t.source_block_ids]


def test_nested_paragraph_and_line_boxes_give_each_line_one_region():
    l1 = _line("l1", (70, 146, 669, 168), "Nửa số liệu bên phải là 18, 19, 20, 22 gồm 4 giá trị.")
    l2 = _line("l2", (70, 171, 299, 192), "Do đó, Q,= (19 + 20) : 2= 19,5.", confidence=0.70)
    layout = [
        {"kind": "text", "bbox": [68, 146, 670, 193], "layout_score": 0.42, "layout_order": 12},
        {"kind": "text", "bbox": [70, 146, 669, 168], "layout_score": 0.55, "layout_order": 11},
        {"kind": "text", "bbox": [70, 171, 299, 192], "layout_score": 0.44, "layout_order": 14},
    ]
    for mode in ("selective", "full"):
        tasks = _route([l1, l2], layout, mode)
        assert [len(_owners(tasks, b)) for b in ("l1", "l2")] == [1, 1]
        text_boxes = [t.bbox for t in tasks if t.kind == "Text"]
        # The two-line parent box would read both lines again; it is gone.
        assert [68, 146, 670, 193] not in [[round(v) for v in b] for b in text_boxes]
        assert {t.layout_order for t in tasks} == {11, 14}


def test_parent_that_owns_a_line_shrinks_away_from_its_child():
    l1 = _line("l1", (70, 100, 600, 120), "Dòng một của đoạn văn.")
    l2 = _line("l2", (70, 125, 600, 145), "Dòng hai có công thức x = 1.")
    layout = [
        {"kind": "text", "bbox": [68, 98, 602, 147], "layout_score": 0.80},
        {"kind": "text", "bbox": [70, 124, 600, 146], "layout_score": 0.90},
    ]
    tasks = _route([l1, l2], layout, "full")
    parent = _owners(tasks, "l1")[0]
    child = _owners(tasks, "l2")[0]
    assert parent is not child
    assert parent.bbox[3] <= 121 and "layout_nested_shrunk" in parent.reasons


def test_empty_child_box_is_kept_when_no_region_covers_it():
    l1 = _line("l1", (70, 100, 600, 120), "Dòng một.")
    layout = [
        {"kind": "text", "bbox": [68, 98, 602, 160], "layout_score": 0.90},
        {"kind": "text", "bbox": [70, 135, 300, 158], "layout_score": 0.50},  # text Tesseract missed
    ]
    tasks = _route([l1], layout, "full")
    # l1 is the only line; the parent keeps its full box, which still covers the child.
    assert len([t for t in tasks if t.kind == "Text"]) == 1
    assert tasks[0].bbox[3] >= 158


def test_formula_boxes_inside_a_table_belong_to_the_table():
    cell = _line("c1", (150, 845, 215, 860), "43—43=0", confidence=0.83)
    layout = [
        {"kind": "table", "bbox": [92, 832, 444, 971], "layout_score": 0.94},
        {"kind": "inline_formula", "bbox": [150, 843, 216, 862], "layout_score": 0.36},
        {"kind": "display_formula", "bbox": [150, 865, 216, 884], "layout_score": 0.35},
    ]
    tasks = _route([cell], layout)
    assert [t.kind for t in tasks] == ["Table"]


def test_text_box_holding_a_formula_reads_it_inline_once():
    line = _line("v1", (78, 482, 522, 524), "s Phương sai là giá trị s?", confidence=0.80)
    layout = [
        {"kind": "text", "bbox": [78, 482, 522, 524], "layout_score": 0.80},
        {"kind": "display_formula", "bbox": [210, 482, 520, 522], "layout_score": 0.76},
    ]
    tasks = _route([line], layout)
    assert [t.action for t in tasks] == [RegionAction.VLM_TEXT]
    assert "inline_formula_detected" in tasks[0].reasons

    # Overlapping but not deduplicated (IoU 0.62): the text box is the formula read twice.
    same = [{"kind": "text", "bbox": [260, 480, 590, 520], "layout_score": 0.5},
            {"kind": "display_formula", "bbox": [200, 480, 500, 520], "layout_score": 0.76}]
    tasks = _route([_line("f1", (262, 482, 498, 518), "x = 1")], same)
    assert [t.action for t in tasks] == [RegionAction.VLM_FORMULA]


def test_line_below_layout_threshold_is_routed_and_merged_with_its_weak_row_formula():
    a_half = _line("a1", (213, 545, 330, 563), "a) (x; y) = (3; 4);", confidence=0.90)
    b_half = _line("b1", (454, 547, 574, 562), "b) (x; y) = (0; ~1).", confidence=0.795)
    layout = [{"kind": "display_formula", "bbox": [213, 544, 331, 564], "layout_score": 0.36}]
    for mode in ("selective", "full"):
        tasks = _route([a_half, b_half], layout, mode)
        assert len(tasks) == 1
        task = tasks[0]
        assert task.kind == "Text" and task.action == RegionAction.VLM_TEXT
        assert {"layout_uncovered", "weak_layout_row_merged"} <= set(task.reasons)
        assert task.bbox[0] <= 213 and task.bbox[2] >= 574
        assert {"a1", "b1"} <= set(task.source_block_ids)


def test_uncovered_line_without_row_partner_stays_its_own_region():
    covered = _line("c1", (70, 100, 600, 120), "Mẫu số liệu sau đây cho biết số bài hát của An:")
    missed = _line("m1", (220, 253, 568, 266), "12 7 10 9 12 9 10 11 10 14.", confidence=0.93)
    layout = [
        {"kind": "text", "bbox": [70, 100, 600, 120], "layout_score": 0.9},
        {"kind": "display_formula", "bbox": [100, 400, 300, 430], "layout_score": 0.9},
    ]
    tasks = _route([covered, missed], layout)
    owner = _owners(tasks, "m1")
    assert len(owner) == 1 and "layout_uncovered" in owner[0].reasons
    assert any(t.action == RegionAction.VLM_FORMULA for t in tasks)


def test_layout_order_is_kept_only_when_valid():
    assert _layout_order(3) == 3 and _layout_order(2.0) == 2
    assert _layout_order(None) is None and _layout_order(-1) is None
    assert _layout_order(True) is None and _layout_order(float("nan")) is None


TESS_Q1 = "Do đó, Q,= (8 + 11) : 2 = 9,5."


def test_formula_agreement_does_not_match_inside_a_decimal_or_a_cut_expression():
    assert formula_agreement("Q_{1} = (8 + 11) : 2 = 9", TESS_Q1) is None
    assert formula_agreement("Q_{1} = (8 + 11) : 2", TESS_Q1) is None
    agreed = formula_agreement("Q_{1} = (8 + 11) : 2 = 9,5", TESS_Q1)
    assert agreed is not None and agreed["code"] == "FORMULA_OCR_AGREED"
    # A colon before the span is a label, not division.
    assert formula_agreement(r"x \in A", "Ta có: x e A")


def test_word_probs_keeps_decimals_whole_and_line_confidence_uses_token_probs():
    assert ("9,5", 1.0) in word_probs([(TESS_Q1, 1.0)])
    assert ("9", 1.0) not in word_probs([(TESS_Q1, 1.0)])
    tess_words = {w for w, _ in word_probs([(TESS_Q1, 1.0)])}
    tokens = [(c, 0.5) for c in "Do đó, $Q_{1} = (8 + 11) : 2 = 9$,"]
    assert line_confidence(tokens, "Text", TESS_Q1, tess_words) == 0.5


def test_numeric_disagreements_compare_numbers_in_the_same_slot():
    assert numeric_disagreements(["Do đó, $Q_{1} = (8 + 11) : 2 = 9$,"], TESS_Q1) == [
        {"line": 0, "read": "9", "ocr": "9,5", "ocr_confidence": None}
    ]
    # Decimal point vs comma and dropped subscripts are not disagreements.
    assert numeric_disagreements([r"Do đó, \(Q_{3} = (19 + 20) : 2 = 19.5\)."], "Do đó, Q,= (19 + 20) : 2= 19,5.") == []
    # A number only one reader saw is not evidence either way.
    assert numeric_disagreements(["x_{1}, x_{2}, ..., x_{n}"], "x,, x....., x„") == []
    assert numeric_disagreements(["12 7 10"], "") == []


def test_fusion_holds_a_vlm_number_that_tesseract_read_differently():
    box = (75.0, 125.0, 277.0, 142.0)
    page = {
        "page_id": 10,
        "page_size": [787.68, 1105.92],
        "review": [],
        "blocks": [{
            "block_id": "p0010_b002", "block_type": "Text", "bbox": list(box),
            "text": TESS_Q1, "confidence": 0.86,
        }],
    }
    fuse_vl_regions(page, [("Text", box, [box])], [([("Do đó, $Q_{1} = (8 + 11) : 2 = 9$,", 0.99, [])], None)])
    vl = next(b for b in page["blocks"] if b["block_id"].startswith("p0010_vl"))
    flag = next(f for f in vl["review_flags"] if f["code"] == "OCR_DUAL_READ_DISAGREE")
    assert flag["severity"] == "warning" and flag["numbers"] == [{"read": "9", "ocr": "9,5", "ocr_confidence": None}]
    # The score now comes from the token probability, not a substring "agreement".
    assert vl["confidence"] == 0.99


def test_decimal_point_and_comma_reads_of_one_line_are_one_read():
    line = (75.0, 176.0, 296.0, 194.0)
    two = (75.0, 146.0, 666.0, 194.0)
    page = {"page_id": 10, "page_size": [787.68, 1105.92], "blocks": [], "review": []}
    summary = fuse_vl_regions(
        page,
        [("Text", two, [two]), ("Text", line, [line])],
        [
            ([("Nửa số liệu bên phải là 18, 19, 20, 22.\n", 0.99, []),
              (r"Do đó, \(Q_{3} = (19 + 20) : 2 = 19.5\).", 0.99, [])], None),
            ([("Do đó, $Q_{3} = (19 + 20) : 2 = 19,5$.", 0.99, [])], None),
        ],
    )
    assert summary["duplicates"] == 1
    content = [b["text"] for b in page["blocks"] if not b.get("excluded_from_content")]
    assert sum("Q_{3}" in t for t in content) == 1


def test_only_a_confident_tesseract_number_outvotes_the_vlm():
    words = [["Do", 0.96], ["(8", 0.96], ["+", 0.96], ["11)", 0.87], [":2", 0.63], ["=", 0.63], ["9,5.", 0.91]]
    assert numeric_disagreements(["Do đó, $Q_{1} = (8 + 11) : 2 = 9$,"], TESS_Q1, words) == [
        {"line": 0, "read": "9", "ocr": "9,5", "ocr_confidence": 0.91}
    ]
    # Tesseract read the closing quote of '"n chia hết cho 2"' as "27" at 0.74.
    shaky = [["câu", 0.96], ["“n", 0.9], ["chia", 0.96], ["hết", 0.96], ["cho", 0.96], ["27", 0.74]]
    assert numeric_disagreements(['Ta nói rằng câu "n chia hết cho 2"'], "câu “n chia hết cho 27", shaky) == []


def test_fusion_uses_tesseract_word_confidences_when_present():
    box = (75.0, 125.0, 277.0, 142.0)

    def page(conf):
        return {
            "page_id": 10, "page_size": [787.68, 1105.92], "review": [],
            "blocks": [{
                "block_id": "p0010_b002", "block_type": "Text", "bbox": list(box), "text": TESS_Q1,
                "confidence": 0.86,
                "ocr_words": [["Do", 0.96], ["đó,", 0.93], ["Q,=", 0.86], ["(8", 0.96], ["+", 0.96],
                              ["11)", 0.87], [":2", 0.63], ["=", 0.63], ["9,5.", conf]],
            }],
        }

    read = [([("Do đó, $Q_{1} = (8 + 11) : 2 = 9$,", 0.99, [])], None)]
    confident, shaky = page(0.91), page(0.60)
    fuse_vl_regions(confident, [("Text", box, [box])], read)
    fuse_vl_regions(shaky, [("Text", box, [box])], read)

    def codes(p):
        vl = next(b for b in p["blocks"] if b["block_id"].startswith("p0010_vl"))
        return {f["code"] for f in vl["review_flags"]}

    assert "OCR_DUAL_READ_DISAGREE" in codes(confident)
    assert "OCR_DUAL_READ_DISAGREE" not in codes(shaky)


def test_uncovered_lines_are_not_grouped_across_an_existing_region():
    top = _line("u1", (70, 100, 600, 118), "Dòng trên không có box layout.")
    mid = _line("k1", (70, 122, 600, 140), "Dòng giữa có box layout riêng.")
    bottom = _line("u2", (70, 144, 600, 162), "Dòng dưới cũng không có box.")
    layout = [{"kind": "text", "bbox": [70, 122, 600, 140], "layout_score": 0.9}]
    tasks = _route([top, mid, bottom], layout)
    assert [len(_owners(tasks, b)) for b in ("u1", "k1", "u2")] == [1, 1, 1]
    region = _owners(tasks, "k1")[0]
    others = [t for t in tasks if t is not region]
    assert all(t.bbox[3] <= 122 or t.bbox[1] >= 140 for t in others)
