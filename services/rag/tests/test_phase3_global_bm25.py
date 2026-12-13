"""Phase 3 unit tests for cross-corpus global_bm25_rank parity, IDF dominance, and ACL isolation."""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import ClassVar

SERVICES_ROOT = Path(__file__).resolve().parents[2]
if str(SERVICES_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICES_ROOT))

from rag.embedding.bge_embedding import CANARY_COSINE_MIN
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.retrieval.corpus import load_retriever
from rag.search.retrieval_lexical import FieldedBM25, global_bm25_rank


class _DummyCounter:
    identity: ClassVar = {"kind": "test-words", "unit": "tokens", "version": 1}

    def count(self, text: str) -> int:
        return max(1, len(text.split()))


class _DummyEncoder:
    counter = _DummyCounter()
    identity: ClassVar = {
        "adapter": "idp-bge-m3-onnx-dense-1",
        "model": "BAAI/bge-m3",
        "model_sha256": "a" * 64,
        "tokenizer_sha256": "b" * 64,
        "dimension": 4,
        "pooling": "cls_l2",
        "max_input_tokens": 128,
        "query_prefix": "",
        "passage_prefix": "",
        "intra_threads": 2,
        "inter_threads": 1,
        "providers": ["CPUExecutionProvider"],
        "onnxruntime": "1.20.0",
        "tokenizers": "0.21.0",
        "cpu_mem_arena": False,
        "memory_pattern": False,
    }

    def canary_vector(self) -> list[float]:
        assert CANARY_COSINE_MIN > 0.99
        return [1.0, 0.0, 0.0, 0.0]

    def encode(self, texts, *, role, **_kwargs):
        import numpy as np

        if role == "passage":
            pass
        vecs = np.tile(np.array([[1.0, 0.0, 0.0, 0.0]], dtype=np.float32), (len(texts), 1))
        return vecs, {"items": len(texts), "truncated_queries": 0}


def _child(cid: str, source_id: str, text: str, title: str = "Chương 1") -> dict:
    return {
        "id": cid,
        "source_id": source_id,
        "section_path": [title],
        "context_path": [title],
        "text": text,
        "search_text": f"{title}\n{text}",
    }


def test_global_bm25_rank_exact_parity_with_unified_fielded_bm25():
    corpus_a = [
        _child("c1", "src-a", "Phương trình vi phân tuyến tính cấp hai hệ số hằng.", title="Giải tích A"),
        _child("c2", "src-a", "Đạo hàm và vi phân hàm nhiều biến liên tục.", title="Giải tích A"),
    ]
    corpus_b = [
        _child("c3", "src-b", "Định luật bảo toàn động lượng trong va chạm đàn hồi.", title="Vật lí B"),
        _child("c4", "src-b", "Phương trình dao động điều hòa con lắc lò xo.", title="Vật lí B"),
    ]
    unified_children = [
        {**c, "id": f"{c['source_id']}::{c['id']}"}
        for c in (*corpus_a, *corpus_b)
    ]

    for fold in (False, True):
        for query in (
            "phương trình vi phân tuyến tính",
            "phuong trinh vi phan",
            "dao động điều hòa lò xo",
        ):
            unified_bm25 = FieldedBM25(unified_children, fold_accents=fold)
            unified_scores = {
                tuple(uid.split("::", 1)): score
                for uid, score in unified_bm25.rank(query)
            }
            global_scores = {
                (sid, cid): score
                for sid, cid, score in global_bm25_rank(
                    [("src-a", FieldedBM25(corpus_a, fold_accents=fold)), ("src-b", FieldedBM25(corpus_b, fold_accents=fold))],
                    query,
                    fold_accents=fold,
                    limit=None,
                )
            }
            assert set(global_scores) == set(unified_scores)
            for key, exp_score in unified_scores.items():
                assert math.isclose(global_scores[key], exp_score, rel_tol=1e-9, abs_tol=1e-12)

    # Auto fold_accents=None decides globally across all corpora together.
    auto_cases = [
        ("phuong trinh vi phan", True),
        ("phương trình vi phân tuyến tính", False),
    ]
    for query, expected_folded in auto_cases:
        unified_bm25 = FieldedBM25(unified_children, fold_accents=expected_folded)
        unified_scores = {
            tuple(uid.split("::", 1)): score
            for uid, score in unified_bm25.rank(query)
        }
        global_scores = {
            (sid, cid): score
            for sid, cid, score in global_bm25_rank(
                [("src-a", FieldedBM25(corpus_a, fold_accents=False)), ("src-b", FieldedBM25(corpus_b, fold_accents=False))],
                query,
                fold_accents=None,
                limit=None,
            )
        }
        assert set(global_scores) == set(unified_scores)
        for key, exp_score in unified_scores.items():
            assert math.isclose(global_scores[key], exp_score, rel_tol=1e-9, abs_tol=1e-12)


def test_global_bm25_prefers_globally_rare_term_over_common_term():
    # "quang hợp" appears only once globally across 3 corpora; "năng lượng" appears in many chunks across all 3.
    doc1 = [
        _child("a1", "doc1", "Năng lượng cơ học và năng lượng nhiệt trong hệ kín."),
        _child("a2", "doc1", "Bảo toàn năng lượng toàn phần trong truyền nhiệt."),
    ]
    doc2 = [
        _child("b1", "doc2", "Chuyển hóa năng lượng trong pin điện hóa học."),
        _child("b2", "doc2", "Năng lượng hoạt hóa và tốc độ phản ứng hóa học."),
    ]
    doc3 = [
        _child("c1", "doc3", "Quá trình quang hợp xảy ra tại lục lạp tế bào thực vật."),
        _child("c2", "doc3", "Cấu trúc mô giậu và diệp lục ở lá xanh."),
    ]
    results = global_bm25_rank(
        [
            ("doc1", FieldedBM25(doc1)),
            ("doc2", FieldedBM25(doc2)),
            ("doc3", FieldedBM25(doc3)),
        ],
        "năng lượng quang hợp",
        limit=10,
    )
    assert results
    top_sid, top_cid, _ = results[0]
    assert (top_sid, top_cid) == ("doc3", "c1")


def test_global_bm25_with_text_retrievers_enforces_allowed_ids(tmp_path):
    enc = _DummyEncoder()
    d1 = tmp_path / "c1"
    d2 = tmp_path / "c2"
    build_corpus(
        [
            TextDocument("src-1", "Định luật Newton thứ nhất về quán tính.\n\nNội dung hạn chế chỉ dành cho giáo viên."),
        ],
        d1,
        encoder=enc,
        max_tokens=16,
    )
    build_corpus(
        [
            TextDocument("src-2", "Định luật Newton thứ hai về gia tốc vật rắn."),
        ],
        d2,
        encoder=enc,
        max_tokens=16,
    )
    ret1, _, _ = load_retriever(d1, encoder=enc)
    ret2, _, _ = load_retriever(d2, encoder=enc)

    # Filter out the chunk mentioning "hạn chế" from ret1 allowed_ids.
    allowed1 = {
        cid
        for cid, ch in ret1.children.items()
        if "hạn chế" not in ch["text"].casefold()
    }
    allowed2 = set(ret2.children)
    assert allowed1 and len(allowed1) < len(ret1.children)

    hits = global_bm25_rank(
        [("src-1", ret1, allowed1), ("src-2", ret2, allowed2)],
        "hạn chế định luật Newton",
        limit=10,
    )
    hit_cids = {cid for _, cid, _ in hits}
    assert hit_cids <= (allowed1 | allowed2)
    assert not any("hạn chế" in ret1.children[cid]["text"].casefold() for sid, cid, _ in hits if sid == "src-1")
