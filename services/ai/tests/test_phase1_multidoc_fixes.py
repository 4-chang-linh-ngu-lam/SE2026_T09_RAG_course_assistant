"""Phase 1 remediation regression tests for multi-doc fusion, global BM25 guards, rerank deadlines, and seed preservation."""

from __future__ import annotations

import threading
import time
from typing import ClassVar
from uuid import uuid4

import numpy as np
import pytest
from rag.indexing.canonical_text import PROJECTION_VERSION
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.retrieval.corpus import load_retriever
from rag.search.text_reranking import PairBudgetError

from app.common.errors import AppError
from app.integrations.document_client import ActiveGrant
from app.modules.tutor import generation
from app.modules.tutor.canonical_fallback import fit_quotable_evidence, fuse_ranked_lists


class _WordCounter:
    identity: ClassVar = {"kind": "test_words", "unit": "tokens", "version": 1}

    def count(self, text: str) -> int:
        return max(1, len(text.split()))


class _SemanticEncoder:
    counter = _WordCounter()

    def __init__(self, target_phrase: str) -> None:
        self.target_phrase = target_phrase
        self.identity = {
            "adapter": "test-compat-bge",
            "model_sha256": "e" * 64,
            "tokenizer_sha256": "f" * 64,
            "dimension": 4,
            "onnxruntime": "1.20.0",
            "tokenizers": "0.21.0",
        }

    def encode(self, texts, **_kwargs):
        rows = []
        for t in texts:
            if self.target_phrase in t.lower():
                vec = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
            else:
                vec = np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float32)
            rows.append(vec)
        return np.stack(rows), {"items": len(texts), "truncated_queries": 0}


def test_cross_doc_dense_cosine_ranks_compatible_corpora_above_round_robin():
    unrel_rec = {
        "id": "u1",
        "source_id": "doc-unrelated",
        "page": 1,
        "text": "Lịch sử hình thành hệ mặt trời và các hành tinh vòng ngoài.",
        "source_spans": [{"start": 0, "end": 58, "source_start": 0, "source_end": 58, "page": 1}],
        "_dense_score": 0.12,
        "_compat_profile_id": "compat-1",
    }
    rel_rec = {
        "id": "r1",
        "source_id": "doc-biology",
        "page": 3,
        "text": "Quá trình trao đổi khí qua khí khổng ở bề mặt biểu bì lá.",
        "source_spans": [{"start": 0, "end": 57, "source_start": 0, "source_end": 57, "page": 3}],
        "_dense_score": 0.94,
        "_compat_profile_id": "compat-1",
    }
    fused = fuse_ranked_lists(
        [[unrel_rec], [rel_rec]],
        "cơ chế mở đóng lỗ khí trên lá xanh",
        indexed_sources={"doc-unrelated", "doc-biology"},
    )
    assert fused[0]["source_id"] == "doc-biology"


def test_attach_global_bm25_preserves_neighbor_window_materializes_and_guards_g1(tmp_path):
    enc = _SemanticEncoder("lục lạp")
    tbl_doc = (
        "| Đại lượng | Ký hiệu | Giá trị |\n"
        "| --- | --- | --- |\n"
        "| Quang hợp ở thực vật | QH | Rất cao |\n"
        "| Hô hấp hiếu khí | HH | Trung bình |\n"
    )
    d1 = tmp_path / "c1"
    d2 = tmp_path / "c2"
    build_corpus([TextDocument("s1", tbl_doc)], d1, encoder=enc, max_tokens=28, source_projection=PROJECTION_VERSION)
    build_corpus([TextDocument("s2", "Mở đầu chung về tế bào.\n\nNội dung quang hợp thực vật ở lục lạp.")],
                 d2, encoder=enc, max_tokens=16, source_projection=PROJECTION_VERSION)
    ret1, _, _ = load_retriever(d1, encoder=enc)
    ret2, _, _ = load_retriever(d2, encoder=enc)

    active = [
        (ActiveGrant(document_id=uuid4(), document_version_id=uuid4(), source_id="s1"), ret1),
        (ActiveGrant(document_id=uuid4(), document_version_id=uuid4(), source_id="s2"), ret2),
    ]
    existing_win = {
        "id": "win-s2",
        "level": "window",
        "source_id": "s2",
        "text": "Mở đầu chung về tế bào.\n\nNội dung quang hợp thực vật ở lục lạp.",
        "source_spans": [{"start": 0, "end": 62, "source_start": 0, "source_end": 62}],
        "child_ids": list(ret2.children),
        "_retrieval_arms": ["dense"],
    }

    folded_hits = generation._attach_global_bm25_hits(active, {"s1", "s2"}, "quang hop o thuc vat", [[existing_win]])
    assert folded_hits
    assert all("lexical" not in (item.get("_retrieval_arms") or ()) for item in folded_hits)
    assert any("lexical_accent_fallback" in (item.get("_retrieval_arms") or ()) for item in folded_hits)
    tbl_hits = [item for item in folded_hits if item["source_id"] == "s1"]
    if tbl_hits:
        assert "| Đại lượng | Ký hiệu |" in tbl_hits[0]["text"]
    reused = next(item for item in folded_hits if item["source_id"] == "s2")
    assert reused["id"] == "win-s2"


def test_multidoc_rerank_respects_cancel_deadline_splits_overflow_group_and_avoids_pinning():
    class _SplitGroupReranker:
        def score(self, _q, texts):
            if any(len(t) > 60 for t in texts):
                raise PairBudgetError("overflow")
            return np.asarray([3.0 if "trọng tâm" in t else 0.5 for t in texts], dtype=np.float32), {}

    ret = type("Ret", (), {
        "children": {
            "big": {"search_text": "X " * 40},
            "good": {"search_text": "kiến thức trọng tâm bài học"},
            "mid": {"search_text": "nội dung phụ trợ"},
        }
    })()
    candidates = [
        {"id": "c-unscored", "source_id": "s1", "text": "Z " * 45},
        {"id": "c-group", "source_id": "s1", "child_ids": ["big", "good"], "text": "g"},
        {"id": "c-mid", "source_id": "s1", "child_ids": ["mid"], "text": "m"},
    ]
    ordered, status = generation._rerank_candidates_with_status(
        _SplitGroupReranker(), "q", candidates, {"s1": ret}
    )
    assert status == "applied_partial"
    assert ordered[0]["id"] == "c-group"
    assert ordered[1]["id"] == "c-mid"
    assert ordered[2]["id"] == "c-unscored"

    slow_out, slow_status = generation._rerank_candidates_with_status(
        _SplitGroupReranker(), "q", candidates, {"s1": ret}, deadline=time.monotonic() - 1.0
    )
    assert slow_out is None and slow_status == "skipped_soft_deadline"

    ev = threading.Event()
    ev.set()
    with pytest.raises(AppError) as exc:
        generation._rerank_candidates_with_status(
            _SplitGroupReranker(), "q", candidates, {"s1": ret}, cancelled=ev
        )
    assert exc.value.status_code == 409


def test_fit_quotable_evidence_seed_char_span_protects_primary_seed_over_left_neighbor():
    left_neighbor = " ".join(f"đoạn dẫn nhập bên trái dài số {i} không liên quan" for i in range(45)) + ".\n\n"
    primary_seed = "Định nghĩa chính xác: Khoảng biến thiên là hiệu giữa giá trị lớn nhất và giá trị nhỏ nhất."
    full_text = left_neighbor + primary_seed
    rec = {
        "id": "win-seed",
        "level": "window",
        "source_id": "doc-1",
        "page": 2,
        "section_path": ["Thống kê"],
        "text": full_text,
        "source_spans": [{"start": 0, "end": len(full_text), "source_start": 0, "source_end": len(full_text), "page": 2}],
        "_seed_char_span": (len(left_neighbor), len(full_text)),
    }
    fitted = fit_quotable_evidence([rec], question="câu hỏi hoàn toàn khác")
    assert fitted
    assert "Khoảng biến thiên là hiệu giữa giá trị lớn nhất" in fitted[0]["text"]
