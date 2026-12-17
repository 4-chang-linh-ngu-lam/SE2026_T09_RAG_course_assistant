from app.modules.versions.service import project_canonical


def test_project_canonical_renders_html_table_as_gfm_and_wraps_equations():
    artifact = {
        "pages": [
            {
                "page_number": 87,
                "blocks": [
                    {"block_id": "h1", "type": "SectionHeader", "text": "2. Ý nghĩa"},
                    {
                        "block_id": "t1",
                        "type": "Table",
                        "text": "Nhóm | Tần số [160 ; 163) | 6 [163 ; 166) | 11",
                        "table_html": (
                            "<table><tr><td>Nhóm</td><td>Tần số</td></tr>"
                            "<tr><td>[160 ; 163)</td><td>6</td></tr>"
                            "<tr><td>[163 ; 166)</td><td>11</td></tr></table>"
                        ),
                    },
                    {
                        "block_id": "eq1",
                        "type": "Equation",
                        "text": "R=a_{6}-a_{1}=15",
                        "latex": ["R=a_{6}-a_{1}=15"],
                        "source": "paddleocr_vl_gguf",
                    },
                ],
            }
        ]
    }
    projection = project_canonical(artifact, "PDF")
    assert len(projection.pages) == 1
    page = projection.pages[0]
    assert page.paragraphs[0] == "2. Ý nghĩa"
    assert page.paragraphs[1] == (
        "| Nhóm | Tần số |\n| --- | --- |\n| [160 ; 163) | 6 |\n| [163 ; 166) | 11 |"
    )
    assert page.paragraphs[2] == "$$\nR=a_{6}-a_{1}=15\n$$"
    assert page.formulas == ["R=a_{6}-a_{1}=15"]
    assert [entry.label for entry in projection.outline] == ["2. Ý nghĩa"]


def test_project_canonical_filters_page_chrome_and_short_ocr_dust_while_keeping_real_short_tokens():
    artifact = {
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"type": "PageHeader", "text": "Chương III"},
                    {"type": "PageFooter", "text": "Đọc bản mới nhất trên hoc10.vn"},
                    {"type": "PageNumber", "text": "85"},
                    {"type": "Picture", "text": "Hình 1"},
                    {"type": "Text", "text": 'pP"', "held": True, "source": "tesseract_ocr", "confidence": 0.2},
                    {"type": "Text", "text": "kỳ.", "held": True, "source": "tesseract_ocr", "confidence": 0.55},
                    {"type": "Text", "text": "#", "held": False, "source": "tesseract_ocr", "confidence": 0.65},
                    {"type": "Text", "text": "ö", "held": False, "source": "tesseract_ocr", "confidence": 0.61},
                    {"type": "Text", "text": "1.", "held": False, "source": "tesseract_ocr", "confidence": 0.9},
                    {"type": "Text", "text": "Giải", "held": False, "source": "tesseract_ocr", "confidence": 0.97},
                    {"type": "Text", "text": "$x$", "held": True, "source": "paddleocr_vl_gguf", "confidence": 0.5},
                    {
                        "type": "Text",
                        "text": "Ví dụ 1 Bảng 4 biểu diễn mẫu số liệu ghép nhóm.",
                        "held": True,
                        "source": "paddleocr_vl_gguf",
                        "confidence": 0.42,
                    },
                ],
            }
        ]
    }
    projection = project_canonical(artifact, "PDF")
    assert projection.pages[0].paragraphs == [
        "1.",
        "Giải",
        "$x$",
        "Ví dụ 1 Bảng 4 biểu diễn mẫu số liệu ghép nhóm.",
    ]
