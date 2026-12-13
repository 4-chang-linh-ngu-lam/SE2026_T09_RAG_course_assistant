"""Phase 1 remediation regression tests for RAG retrieval, projection, chunking, and indexing."""

from __future__ import annotations

import gc
import json
import sys
import time
import weakref
from pathlib import Path

SERVICES_ROOT = Path(__file__).resolve().parents[2]
if str(SERVICES_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICES_ROOT))

import numpy as np
import pytest

from rag.chunking.boundary_cost import candidate_points
from rag.chunking.chunk_boundaries import layout_packets
from rag.chunking.chunk_views import index_parts, materialize
from rag.chunking.chunking import chunk_text, split_text
from rag.chunking.text_atoms import inspect_table, math_closed
from rag.chunking.text_source import is_display_line, parse_text
from rag.idp.canonical.projection import canonical_to_markdown
from rag.indexing.rag_corpus import TextDocument, build_corpus, load_index_bundle
from rag.retrieval.corpus import corpus_is_compatible, load_retriever
from rag.retrieval.retrieval import RetrievalConfig
from rag.search.retrieval_lexical import FieldedBM25, global_bm25_rank_with_meta
from rag.search.retrieval_plan import SearchRequest, anchors
from rag.search.text_reranking import PairBudgetError
from test_rag_core import FakeEncoder, WordCounter


def test_rerank_batched_prefilter_slot_pinning_and_deadline_tracking(tmp_path):
    texts = [
        "Đoạn dài hạng đầu vượt ngưỡng cặp câu hỏi " + ("nội dung nhiễu " * 14),
        "Khái niệm quán tính và định luật một Newton.",
        "Nội dung cốt lõi định luật hai Newton lực bằng khối lượng nhân gia tốc.",
        "Định luật ba Newton về lực và phản lực.",
    ]
    docs = [TextDocument(f"s{i}", t) for i, t in enumerate(texts, 1)]
    enc = FakeEncoder()
    enc.identity = {**FakeEncoder.identity, "max_input_tokens": 128}
    cdir = tmp_path / "c_prefilter"
    build_corpus(docs, cdir, encoder=enc, max_tokens=128)

    class _PrefilterBatchReranker:
        def __init__(self, *, slow: bool = False):
            self.identity = {"adapter": "test-prefilter", "max_pair_tokens": 20}
            self.batch_sizes: list[int] = []
            self.slow = slow

        def fits_pair_budget(self, _query: str, text: str) -> bool:
            return len(text) < 120

        def score(self, _query: str, cands, *, batch_size=8):
            del batch_size
            self.batch_sizes.append(len(cands))
            if any(len(c) >= 120 for c in cands):
                raise PairBudgetError("pair_over_budget")
            if self.slow:
                time.sleep(0.08)
            out = np.array(
                [5.0 if "cốt lõi" in c else 1.0 for c in cands],
                dtype=np.float32,
            )
            return out, {"items": len(cands), "max_pair_tokens_observed": 16}

    reranker = _PrefilterBatchReranker()
    retriever, _, _ = load_retriever(
        cdir,
        encoder=enc,
        reranker=reranker,
        config=RetrievalConfig(arms=("dense", "lexical"), rerank_limit=4, seed_limit=4, decompose_comparisons=False),
    )
    resp = retriever.retrieve(SearchRequest("đoạn dài định luật Newton"), authorize=lambda: set(retriever.children))
    rr = resp["trace"]["passes"][-1]["rerank"]
    assert rr["status"] == "applied_partial"
    assert rr["skipped_budget"] == 1
    assert "skipped_deadline" not in rr
    assert reranker.batch_sizes == [4, 3]
    top_child = retriever.children[resp["ranked_child_ids"][0]]
    assert "cốt lõi" in top_child["text"]
    tail_child = retriever.children[resp["ranked_child_ids"][-1]]
    assert len(tail_child["text"]) >= 120

    slow_reranker = _PrefilterBatchReranker(slow=True)
    slow_ret, _, _ = load_retriever(
        cdir,
        encoder=enc,
        reranker=slow_reranker,
        config=RetrievalConfig(
            arms=("dense", "lexical"),
            rerank_limit=4,
            seed_limit=4,
            decompose_comparisons=False,
            soft_deadline_ms=1,
        ),
    )
    slow_resp = slow_ret.retrieve(SearchRequest("định luật Newton"), authorize=lambda: set(slow_ret.children))
    assert slow_resp["trace"]["passes"][-1]["rerank"]["status"] == "skipped_soft_deadline"


def test_structure_arm_page_anchor_bai_disambiguation_and_x_bang_2(tmp_path):
    assert ("bảng", "2") not in anchors("x bang 2", accept_unaccented=True)
    assert ("bảng", "2") not in anchors("tong bang 12", accept_unaccented=True)
    assert ("bảng", "2") in anchors("bang 2", accept_unaccented=True)
    assert ("bảng", "2") in anchors("theo bang 2", accept_unaccented=True)

    doc = (
        "# Chương 1\n\n"
        "## Bài 14. Các số đặc trưng đo độ phân tán\n\n"
        "Khoảng biến thiên đo độ phân tán của mẫu số liệu.\n\n"
        "# Chương 2\n\n"
        "### Bài tập\n\n"
        "Bài tập 14. Tính giá trị biểu thức lượng giác.\n\n"
        "Bài 3. Giải phương trình bậc nhất một ẩn.\n"
    )
    enc = FakeEncoder()
    cdir = tmp_path / "c_struct"
    build_corpus([TextDocument("doc", doc)], cdir, encoder=enc, max_tokens=64)
    ret, _, _ = load_retriever(cdir, encoder=enc)
    all_ids = lambda: set(ret.children)

    lesson_res = ret.retrieve(SearchRequest("Lý thuyết Bài 14 trang 5"), authorize=all_ids)
    assert "Khoảng biến thiên" in ret.children[lesson_res["ranked_child_ids"][0]]["text"]

    ex_res = ret.retrieve(SearchRequest("Giải bài tập 14 trang 99"), authorize=all_ids)
    assert "lượng giác" in ret.children[ex_res["ranked_child_ids"][0]]["text"]


def test_global_bm25_no_false_auto_fold_on_level_tone_accented_query():
    docs_a = [{"id": "a1", "source_id": "da", "section_path": ["Đạo hàm"], "text": "Phương trình tiếp tuyến trong mặt phẳng."}]
    docs_b = [{"id": "b1", "source_id": "db", "section_path": ["Hàm số"], "text": "Cho biểu thức trong bài toán cực trị."}]

    hits_accented, meta_accented = global_bm25_rank_with_meta(
        [("da", FieldedBM25(docs_a)), ("db", FieldedBM25(docs_b))],
        "cho phương trình trong bài",
    )
    assert hits_accented
    assert meta_accented["fold_accents_used"] is False

    hits_unaccented, meta_unaccented = global_bm25_rank_with_meta(
        [("da", FieldedBM25(docs_a)), ("db", FieldedBM25(docs_b))],
        "phuong trinh tiep tuyen",
    )
    assert hits_unaccented
    assert meta_unaccented["fold_accents_used"] is True


def test_projection_superseded_math_pipes_and_table_html_fallback():
    artifact = {
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {
                        "type": "Text",
                        "text": "Dòng cũ bị thay thế",
                        "held": True,
                        "review_flags": [{"code": "LINE_SUPERSEDED", "severity": "warning"}],
                    },
                    {
                        "type": "Table",
                        "text": "flat",
                        "markdown": "",
                        "table_html": "<table><tr><th>Biểu thức</th><th>Xác suất</th></tr><tr><td>$|x| + |y|$</td><td>$P(A|B)$</td></tr></table>",
                    },
                ],
            }
        ]
    }
    md, _ = canonical_to_markdown(artifact)
    assert "Phần tài liệu chưa dùng được" not in md
    assert r"$\vert x\vert + \vert y\vert$" in md
    assert r"$P(A\vert B)$" in md
    assert inspect_table(md.split("\n\n")[-1])["valid"] is True


def test_text_units_boundaries_mcq_abbreviations_and_solution_proof():
    doc = (
        "# Bài 1\n\n"
        "## Hoạt động 1. Khám phá\n\nNội dung hoạt động.\n\n"
        "Tổng quát: Công thức cộng hai số hữu tỉ.\n\n"
        "### Ghi nhớ\n\nKiến thức cốt lõi cần nhớ.\n\n"
        "> Định lý 1. Tổng ba góc trong tam giác bằng 180 độ.\n\n"
        "Đoạn văn thường ngay sau quote định lý.\n\n"
        "## Định lý 2\n\n### Chứng minh\n\nTa xét tam giác ABC.\n\n"
        "# Bài tập cuối chương I\n\n"
        "1. Bài một.\nLời giải:\n1. Bước một.\n2. Bước hai.\n2. Bài hai.\n"
    )
    bundle = chunk_text(doc, source_id="s", counter=WordCounter(), max_tokens=200)
    assert bundle["report"]["pass"], bundle["report"]["errors"]
    parents = bundle["parents"]

    act = next(p for p in parents if "Nội dung hoạt động" in p["text"])
    tq = next(p for p in parents if "Tổng quát:" in p["text"])
    ghi_nho = next(p for p in parents if "Kiến thức cốt lõi" in p["text"])
    assert tq["unit_anchor"] != act["unit_anchor"] and tq["unit_kind"] == "statement"
    assert ghi_nho["unit_anchor"] != act["unit_anchor"]

    thm_quote = next(p for p in parents if "Định lý 1." in p["text"])
    after_quote = next(p for p in parents if "Đoạn văn thường" in p["text"])
    assert thm_quote["unit_anchor"] != after_quote["unit_anchor"]
    assert after_quote["unit_kind"] == "prose"

    thm2 = next(p for p in parents if p["unit_label"] == "Định lý 2")
    proof2 = next(p for p in parents if "Ta xét tam giác ABC." in p["text"])
    assert proof2["unit_id"] == thm2["unit_id"]

    ex1 = next(p for p in parents if "Bài một." in p["text"])
    ex2 = next(p for p in parents if "Bài hai." in p["text"])
    assert not ex1["unit_boundary_ambiguous"]
    assert not ex2["unit_boundary_ambiguous"]
    assert ex2["unit_kind"] == "exercise" and ex2["unit_label"] == "2"

    mcq = "Câu nào sau đây đúng?\nA. Lựa chọn 1\nB. Lựa chọn 2\nE. Lựa chọn 5\n"
    kinds = {kind for _, _, kind in layout_packets(mcq)}
    assert {"introduced_list", "introduced_first_item"} <= kinds
    bullets = "Các ý:\n• Ý thứ nhất\n• Ý thứ hai\n"
    assert any(k == "list" for _, _, k in layout_packets(bullets))

    sample = "Định lý 1. Nếu a > 0 thì xem VD. 2 ở Tr. 15."
    pts = candidate_points(sample)
    assert len(pts) == 2


def test_math_pipes_trailing_punct_table_header_join_zero_row_and_whitespace_barrier():
    tbl = "| Ký hiệu | Công thức |\n| --- | --- |\n| $|x|$ | $\\(a | b\\)$ |\n"
    info = inspect_table(tbl)
    assert info["valid"] and info["columns"] == 2

    assert is_display_line("$$E = mc^2$$.") is True
    assert math_closed("$$\nx = 1\n$$.") is True
    assert [b["kind"] for b in parse_text("$$\nx = 1\n$$.\n")] == ["math"]

    big_table = (
        "| Cột 1 | Cột 2 |\n| --- | --- |\n"
        "| Một dòng dữ liệu rất dài gồm nhiều từ khóa khoa học tự nhiên | 10 |\n"
        "| Hai | 20 |\n"
    )
    bundle = chunk_text(big_table, source_id="tbl", counter=WordCounter(), max_tokens=22)
    assert bundle["report"]["pass"], bundle["report"]["errors"]
    header_child = bundle["children"][0]
    row2_child = bundle["children"][-1]
    assert "table_header_only" in header_child["review_flags"]
    assert header_child["retrieval_eligible"] is False
    assert header_child["context_eligible"] is True
    assert "\n\n\n" not in row2_child["index_body"]
    children = {c["id"]: c for c in bundle["children"]}
    parents = {p["id"]: p for p in bundle["parents"]}
    view = materialize(
        {
            "id": row2_child["id"],
            "level": "child",
            "source_id": row2_child["source_id"],
            "section_path": row2_child["section_path"],
            "context_path": row2_child["context_path"],
            "parent_id": row2_child["parent_id"],
            "parent_start": row2_child["parent_start"],
            "parent_end": row2_child["parent_end"],
            "text": row2_child["text"],
            "source_spans": row2_child["source_spans"],
            "child_ids": [row2_child["id"]],
        },
        children,
        parents,
        set(children),
    )
    assert view is not None and "\n\n\n" not in view["text"]
    assert inspect_table(view["text"])["valid"] is True
    _, idx_body = index_parts(row2_child, parents)
    assert inspect_table(idx_body)["valid"] is True

    formula = "$$\n" + " + ".join(f"w_{i}" for i in range(40)) + "\n$$"
    mixed = "Mở đầu ngắn gọn vừa khít. " + "\n\n" + formula + "\n\nKết thúc."
    ranges = split_text(mixed, [], WordCounter(), limit=12)
    assert all(mixed[a:b].strip() for a, b, _ in ranges)


def test_retriever_gc_cycle_free_canary_tamper_and_embedding_cache(tmp_path):
    received_cache_dirs: list = []
    enc = FakeEncoder()
    enc.identity = {
        **FakeEncoder.identity,
        "max_input_tokens": 32,
        "onnxruntime": "1.20.0",
        "tokenizers": "0.21.0",
    }
    enc.canary_vector = lambda: [1.0] + [0.0] * 31
    orig_encode = enc.encode

    def spy_encode(texts, *, role, cache_dir=None, **kwargs):
        if role == "passage":
            received_cache_dirs.append(cache_dir)
        return orig_encode(texts, role=role, **kwargs)

    enc.encode = spy_encode
    cache_dir = tmp_path / "emb_cache"
    corpus_dir = tmp_path / "corpus"
    manifest = build_corpus(
        [TextDocument("d1", "# Chương 1\n\nHàm số bậc nhất y = ax + b có đồ thị là đường thẳng.")],
        corpus_dir,
        encoder=enc,
        max_tokens=128,
        embedding_cache_dir=cache_dir,
    )
    assert received_cache_dirs == [cache_dir]
    assert "embeddings/canary.json" in manifest["payload_sha256"]
    assert load_index_bundle(corpus_dir)["manifest"]["payload_sha256"]["embeddings/canary.json"]
    bundles = json.loads((corpus_dir / "bundles.json").read_text("utf-8"))
    assert bundles[0]["config"]["max_input_budget"] == 32

    retriever, _, _ = load_retriever(corpus_dir, encoder=enc)
    ref = weakref.ref(retriever)
    del retriever
    gc.collect()
    assert ref() is None

    (corpus_dir / "embeddings" / "canary.json").write_text("{}", encoding="utf-8")
    assert corpus_is_compatible(corpus_dir, encoder=enc) is False
    with pytest.raises(ValueError, match="checksum"):
        load_index_bundle(corpus_dir)
