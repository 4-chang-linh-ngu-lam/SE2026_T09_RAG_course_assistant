"""Wave 1 unit & retrieval tests for subject-aware shorthand, hard anchors, and global summary."""

from __future__ import annotations

import numpy as np

from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.retrieval.corpus import load_retriever
from rag.retrieval.global_summary import (
    GLOBAL_SUMMARY_VERSION,
    chunk_summary_priority,
    is_global_summary_query,
    select_global_summary_records,
)
from rag.retrieval.retrieval import RetrievalConfig
from rag.search.retrieval_plan import (
    SearchRequest,
    anchors,
    expand_vietnamese_shorthand,
    extract_structural_anchors,
)


class _WordCounter:
    def __init__(self) -> None:
        self.identity = {"kind": "wave1-words", "unit": "tokens", "version": 1}

    def count(self, text: str) -> int:
        return max(1, len(text.split()))


class _UnitEncoder:
    def __init__(self) -> None:
        self.counter = _WordCounter()
        self.identity = {"adapter": "wave1-stub", "dimension": 8, "passage_prefix": ""}

    def encode(self, texts, **_kwargs):
        vecs = np.ones((len(texts), 8), dtype=np.float32)
        vecs /= np.linalg.norm(vecs, axis=1, keepdims=True)
        return vecs, {"items": len(texts)}


def test_subject_aware_shorthand_and_unit_guard():
    # Math context via query cues expands dt, tg, cm safely.
    assert (
        expand_vietnamese_shorthand("cthuc tinh dt tg")
        == "công thức tinh diện tích tam giác"
    )
    assert (
        expand_vietnamese_shorthand("cthuc tính dt tg")
        == "công thức tính diện tích tam giác"
    )
    assert expand_vietnamese_shorthand("cm tg cân") == "chứng minh tam giác cân"

    # Physical unit guard: "cm" preceded by a number must NOT expand to "chứng minh".
    assert expand_vietnamese_shorthand("Cho đoạn thẳng AB = 5 cm") == "Cho đoạn thẳng AB = 5 cm"
    assert expand_vietnamese_shorthand("AB = 10.5cm") == "AB = 10.5cm"

    # Ambiguous abbreviations do NOT misfire without subject cues or hint.
    assert expand_vietnamese_shorthand("hs lớp 8 hỏi") == "hs lớp 8 hỏi"
    assert expand_vietnamese_shorthand("hs bậc hai") == "hàm số bậc hai"
    assert expand_vietnamese_shorthand("hs lớp 8", subject_hint="Toán 9A") == "hàm số lớp 8"
    assert expand_vietnamese_shorthand("tính tg đi", subject_hint="Vật lí 8") == "tính thời gian đi"
    assert expand_vietnamese_shorthand("viết cthh và lk", subject_hint="KHTN 8") == "viết công thức hóa học và liên kết"


def test_structural_anchor_parser_roman_and_page_filtering(tmp_path):
    assert anchors("Chương III có gì?", accept_unaccented=True) >= {("chương", "3")}
    assert anchors("chuong 2 bai 5 trang 40", accept_unaccented=True) >= {
        ("chương", "2"),
        ("bài", "5"),
        ("trang", "40"),
    }
    parsed = extract_structural_anchors("Dựa vào chương II bài 5, giải bài 3 trang 40")
    assert "2" in parsed["chapters"]
    assert "5" in parsed["lessons"]
    assert "3" in parsed["exercises"] or "3" in parsed["lessons"]
    assert "40" in parsed["pages"]

    enc = _UnitEncoder()
    doc = (
        "# Chương 2. Bài 5. Hằng đẳng thức\n\n"
        "Kiến thức lý thuyết bài 5 ở trang 38.\n\n"
        "Bài tập 3. Tính nhanh giá trị biểu thức sau ở trang 40.\n\n"
        "Bài tập 3. Phần luyện tập nâng cao ở trang 42.\n"
    )
    cdir = tmp_path / "anchors"
    build_corpus([TextDocument("doc-anchor", doc)], cdir, encoder=enc, max_tokens=48)
    ret, _, _ = load_retriever(
        cdir,
        encoder=enc,
        config=RetrievalConfig(arms=("lexical", "structure"), enable_recovery=False),
    )
    # Inject page metadata cleanly onto children matching the page texts.
    for cid, child in ret.children.items():
        if "trang 38" in child["text"]:
            child["page"] = 38
            ret._page_anchors[cid] = {("trang", "38"), ("page", "38")}
        elif "trang 40" in child["text"]:
            child["page"] = 40
            ret._page_anchors[cid] = {("trang", "40"), ("page", "40")}
        elif "trang 42" in child["text"]:
            child["page"] = 42
            ret._page_anchors[cid] = {("trang", "42"), ("page", "42")}

    res = ret.retrieve(
        SearchRequest("Dựa vào bài 5, giải bài 3 trang 40"),
        authorize=lambda: set(ret.children),
    )
    top_text = ret.children[res["ranked_child_ids"][0]]["text"]
    assert "trang 40" in top_text


def test_global_summary_exclusions_role_priority_and_round_robin():
    assert is_global_summary_query("Tóm tắt kiến thức trọng tâm trong tài liệu lớp") is True
    assert is_global_summary_query("Tóm tắt chương 3") is True
    assert is_global_summary_query("Tóm tắt đề bài câu 2") is False
    assert is_global_summary_query("Tóm tắt lời giải bài tập 3") is False
    assert is_global_summary_query("Tóm tắt và giải phương trình x + 2 = 5") is False

    sources = [
        (
            "doc-chem",
            "Hóa học 10",
            [
                {
                    "id": "c-warm",
                    "source_id": "doc-chem",
                    "section_id": "sec-ch3",
                    "section_path": ["Chương 3. Liên kết hóa học", "Bài 1"],
                    "unit_kind": "warmup",
                    "text": "Hoạt động khởi động: Vì sao nguyên tử liên kết với nhau?",
                    "page": 50,
                    "source_spans": [{"start": 0, "end": 55, "page": 50}],
                },
                {
                    "id": "c-def",
                    "source_id": "doc-chem",
                    "section_id": "sec-ch3",
                    "section_path": ["Chương 3. Liên kết hóa học", "Bài 1"],
                    "unit_kind": "definition",
                    "text": "Ghi nhớ: Liên kết ion được hình thành bởi lực hút tĩnh điện giữa các ion mang điện tích trái dấu.",
                    "page": 52,
                    "source_spans": [{"start": 0, "end": 96, "page": 52}],
                },
                {
                    "id": "c-ex",
                    "source_id": "doc-chem",
                    "section_id": "sec-ch4",
                    "section_path": ["Chương 4. Phản ứng oxi hóa khử", "Bài 2"],
                    "unit_kind": "summary",
                    "text": "Tóm tắt chương 4: Phản ứng oxi hóa khử luôn có sự nhường và nhận electron.",
                    "page": 70,
                    "source_spans": [{"start": 0, "end": 73, "page": 70}],
                },
            ],
        ),
        (
            "doc-bio",
            "Sinh học 10",
            [
                {
                    "id": "b-ch3",
                    "source_id": "doc-bio",
                    "section_id": "sec-b3",
                    "section_path": ["Chương 3. Trao đổi chất ở tế bào"],
                    "unit_kind": "key_points",
                    "text": "Kiến thức trọng tâm: Màng sinh chất vận chuyển các chất qua kênh protein.",
                    "page": 44,
                    "source_spans": [{"start": 0, "end": 72, "page": 44}],
                }
            ],
        ),
    ]

    assert chunk_summary_priority(sources[0][2][1]) == 0
    assert chunk_summary_priority(sources[0][2][0]) == 2

    broad = select_global_summary_records(
        sources,
        query="Tóm tắt kiến thức trọng tâm trong tài liệu lớp",
        max_records=10,
    )
    assert broad["version"] == GLOBAL_SUMMARY_VERSION
    assert broad["documents_covered"] == 2
    ids = [rec["id"] for rec in broad["records"]]
    assert ids[0] == "c-def"  # definition/Ghi nhớ beats warmup activity in sec-ch3
    assert "c-warm" not in ids  # deduplicated per section
    assert ids[1] == "b-ch3"  # round-robin covers second document before sec-ch4

    ch3 = select_global_summary_records(sources, query="Tóm tắt chương 3", max_records=10)
    assert ch3["chapter_filtered"] is True
    assert set(ch3["ambiguous_chapter_docs"]) == {"Hóa học 10", "Sinh học 10"}
    assert [r["source_id"] for r in ch3["records"]] == ["doc-chem", "doc-bio"]
