from idp.canonical.schema import block_payload
from idp.config import RouterConfig, resolve_profile
from idp.evidence.vl_fusion import fuse_vl_regions
from idp.pipeline.region_router import RegionAction, RegionRouter
from idp.pipeline.reporting import maybe_upgrade_auto_profile
from idp.processing.formula import normalize_math_delimiters
from idp.processing.reading_order import order_page_blocks
from idp.processing.vi_ocr_check import has_suspicious_vi_ocr


def test_has_suspicious_vi_ocr_catches_real_defects_and_allows_clean_textbook_prose():
    assert has_suspicious_vi_ocr("Khoảng hiển thiên càng lồn thì mẫu số liệu càng phần tán.")
    assert has_suspicious_vi_ocr("Giá trị cực tiểu của hầm số đã cho bằng:")
    assert has_suspicious_vi_ocr("Lĩ dụ 10 đánh giả học nghễ đánh máy")
    assert has_suspicious_vi_ocr("Đối với mẫu số liệu l⁄4 Tính khoảng biến thiên")
    assert has_suspicious_vi_ocr("điểm đặt tạị gốc tọa độ")
    assert has_suspicious_vi_ocr("thầm định sặch giáo khoa")
    assert has_suspicious_vi_ocr("giá trị lớn mộl chút")

    clean_sentences = [
        "Gọi $a_{1}$, $a_{m+1}$ lần lượt là đầu mút trái của nhóm 1, đầu mút phải của nhóm m.",
        "Hiệu $R = a_{m+1} - a_{1}$ được gọi là khoảng biến thiên của mẫu số liệu ghép nhóm đó.",
        "Trong các đại lượng đo mức độ phân tán của mẫu số liệu ghép nhóm, khoảng biến thiên dễ tính toán.",
        "Cho hai vectơ $\\vec{a}$ và $\\vec{b}$ khác vectơ-không tạo với nhau góc nhọn.",
        "Đồ thị hàm số có đường tiệm cận đứng $x = x_{0}$ và tiệm cận ngang $y = 2$.",
        "Tính nguyên hàm và tích phân của hàm số logarit, parabol trên đoạn $[1; e]$.",
        "Độ dài đơn vị centimet, parabol nhận trục tung làm trục đối xứng.",
        "Phương trình đường thẳng trong không gian Oxyz đi qua trung điểm cạnh hình chóp.",
        "Xác suất có điều kiện của biến cố A khi biết biến cố B đã xảy ra.",
        "Tính chất hóa học của glucozơ, fructozơ, saccarozơ và xenlulozơ trong môi trường axit.",
        "Độ dài bước sóng đo bằng mét, vận tốc tức thời và đạo hàm cấp hai.",
        "Khoảng đơn điệu và cực trị của hàm số bậc ba trên tập số thực.",
        "Số trung bình cộng, phương sai và độ lệch chuẩn của mẫu số liệu ghép nhóm.",
        "Góc giữa đường thẳng và mặt phẳng trong khối đa diện đều.",
        "Diện tích hình phẳng giới hạn bởi hai đường cong liên tục.",
    ]
    for sentence in clean_sentences:
        assert has_suspicious_vi_ocr(sentence) == [], sentence


def test_region_router_escalates_high_conf_suspicious_vi_ocr():
    router = RegionRouter(RouterConfig(vlm_mode="selective", early_exit_ocr_confidence=0.85))
    blk = {
        "block_id": "b1",
        "block_type": "Text",
        "bbox": [39.0, 534.0, 316.0, 548.0],
        "text": "Khoảng hiển thiên càng lồn thì mẫu số liệu càng phần tán.",
        "confidence": 0.905,
        "review_flags": [],
    }
    action, _, reasons = router._decide_text_region([blk], blk["bbox"], vlm_enabled=True)
    assert action == RegionAction.VLM_TEXT
    assert "suspicious_vi_ocr" in reasons


def test_order_page_blocks_handles_asymmetric_textbook_and_symmetric_two_column():
    # Page 87 asymmetric 2-column layout (page_width = 503.25).
    blocks = [
        {"block_id": "intro", "block_type": "Text", "bbox": [38.9, 50.4, 275.2, 63.2]},
        {"block_id": "b3_tbl", "block_type": "Table", "bbox": [326.3, 69.9, 454.9, 177.7]},
        {"block_id": "def_1", "block_type": "Text", "bbox": [61.5, 90.3, 270.6, 105.7]},
        {"block_id": "def_2", "block_type": "Text", "bbox": [57.1, 110.8, 305.9, 142.5]},
        {"block_id": "def_3", "block_type": "Text", "bbox": [57.8, 147.4, 306.3, 179.9]},
        {"block_id": "b3_cap", "block_type": "Text", "bbox": [376.6, 184.6, 405.1, 193.4]},
        {"block_id": "vd1", "block_type": "Text", "bbox": [35.5, 211.7, 315.7, 278.6]},
        {"block_id": "b4_tbl", "block_type": "Table", "bbox": [323.3, 216.6, 457.1, 359.1]},
        {"block_id": "giai", "block_type": "Text", "bbox": [38.9, 290.3, 59.9, 298.5]},
        {"block_id": "eq", "block_type": "Equation", "bbox": [90.4, 361.4, 259.0, 377.6]},
        {"block_id": "b4_cap", "block_type": "Text", "bbox": [375.6, 363.3, 404.4, 377.7]},
        {"block_id": "chu_y", "block_type": "Text", "bbox": [39.6, 388.5, 66.8, 399.9]},
        {"block_id": "lt_1", "block_type": "Text", "bbox": [333.8, 387.8, 449.9, 444.1]},
        {"block_id": "cy_body", "block_type": "Text", "bbox": [35.2, 403.7, 315.7, 471.0]},
        {"block_id": "sec2", "block_type": "SectionHeader", "bbox": [37.6, 492.9, 94.6, 509.9]},
        {"block_id": "full", "block_type": "Text", "bbox": [39.6, 517.1, 456.1, 532.5]},
        {"block_id": "footer", "block_type": "PageFooter", "bbox": [12.8, 681.7, 195.7, 694.4]},
    ]
    ordered = order_page_blocks(blocks, 503.25)
    assert [b["block_id"] for b in ordered] == [
        "intro",
        "def_1",
        "def_2",
        "def_3",
        "b3_tbl",
        "b3_cap",
        "vd1",
        "giai",
        "eq",
        "b4_tbl",
        "b4_cap",
        "chu_y",
        "cy_body",
        "lt_1",
        "sec2",
        "full",
        "footer",
    ]

    # Symmetric 50/50 2-column exam layout keeps clean left-column-then-right-column order.
    exam = [
        {"block_id": "r1", "block_type": "Text", "bbox": [280, 50, 480, 70]},
        {"block_id": "l1", "block_type": "Text", "bbox": [20, 50, 220, 70]},
        {"block_id": "r2", "block_type": "Text", "bbox": [280, 90, 480, 110]},
        {"block_id": "l2", "block_type": "Text", "bbox": [20, 90, 220, 110]},
        {"block_id": "r3", "block_type": "Text", "bbox": [280, 130, 480, 150]},
        {"block_id": "l3", "block_type": "Text", "bbox": [20, 130, 220, 150]},
    ]
    assert [b["block_id"] for b in order_page_blocks(exam, 500.0)] == [
        "l1", "l2", "l3", "r1", "r2", "r3",
    ]


def test_fuse_vl_regions_drops_cross_column_overlapping_tesseract_line():
    page = {
        "page_id": 87,
        "page_size": [503.25, 709.5],
        "review": [],
        "blocks": [
            {
                "block_id": "p0087_b046",
                "block_type": "Text",
                "bbox": [38.9, 394.0, 449.9, 419.9],
                "text": "Đối với mẫu số liệu ghép nhóm mà ta biết mẫu số liệu l⁄4 Tính khoảng biến thiên",
                "source": "tesseract_ocr",
                "confidence": 0.936,
                "review_flags": [],
            },
            {
                "block_id": "p0087_vl_src",
                "block_type": "Text",
                "bbox": [35.2, 403.7, 315.7, 471.0],
                "text": "Đối với mẫu số liệu ghép nhóm mà ta biết mẫu số liệu không ghép nhóm",
                "source": "tesseract_ocr",
                "confidence": 0.80,
                "review_flags": [],
            },
        ],
    }
    vl_text = "Đối với mẫu số liệu ghép nhóm mà ta biết mẫu số liệu không ghép nhóm sinh ra nó"
    fuse_vl_regions(
        page,
        [("Text", (35.2, 403.7, 315.7, 471.0), [(35.2, 403.7, 315.7, 471.0)])],
        [([(vl_text, 0.99, [])], None)],
    )
    ids = [b["block_id"] for b in page["blocks"]]
    assert "p0087_b046" not in ids
    assert "p0087_vl000_00" in ids


def test_table_newlines_preserved_on_renorm_and_math_delimiters_normalized():
    pages = [
        {
            "page_id": 1,
            "blocks": [
                {
                    "block_id": "t1",
                    "block_type": "Table",
                    "text": "Nhóm | Tần số\n[160 ; 163) | 6\n[163 ; 166) | 11",
                    "markdown": "<table><tr><td>Nhóm</td><td>Tần số</td></tr></table>",
                },
                {
                    "block_id": "txt1",
                    "block_type": "Text",
                    "text": "Các em hãy giải bài tập toán số liệu thống kê",
                    "markdown": "Các em hãy giải bài tập toán số liệu thống kê",
                },
            ],
        }
    ]
    maybe_upgrade_auto_profile(pages, requested_profile="auto", current_profile=resolve_profile("general"))
    tbl = pages[0]["blocks"][0]
    assert "\n" in tbl["text"]
    assert tbl["text"].splitlines()[0] == "Nhóm | Tần số"
    assert tbl["markdown"].startswith("<table>")

    assert normalize_math_delimiters(r"Cho \([a_{1};a_{2})\) và \[R=a_{2}-a_{1}\]") == (
        "Cho $[a_{1};a_{2})$ và $$R=a_{2}-a_{1}$$"
    )
    payload = block_payload({
        "block_id": "t1",
        "type": "Table",
        "text": r"Nhóm | \([a_{1};a_{2})\)",
        "table_html": r"<table><tr><td>\([a_{1};a_{2})\)</td><td>\(n_{1}\)</td></tr></table>",
        "table_cells": [{"row": 0, "column": 0, "rowspan": 1, "colspan": 1, "text": r"\(n_{1}\)"}],
    })
    assert payload["text"] == "Nhóm | $[a_{1};a_{2})$"
    assert payload["table_html"] == "<table><tr><td>$[a_{1};a_{2})$</td><td>$n_{1}$</td></tr></table>"
    assert payload["table_cells"][0]["text"] == "$n_{1}$"
