"""Tests for TextRetriever dense_backend, load_vectors=False, LRU(32), mixed-accent & shorthand."""

from __future__ import annotations

import json
import uuid
from typing import ClassVar

import numpy as np
import pytest
from qdrant_client import QdrantClient
from qdrant_client.http import models

from rag.indexing.qdrant_store import QdrantCorpusIndex
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.retrieval.corpus import load_retriever
from rag.retrieval.retrieval import RetrievalConfig
from rag.search.retrieval_plan import (
    SearchRequest,
    expand_vietnamese_shorthand,
    has_anaphoric_reference,
    make_plan,
    should_use_context_hint,
)


class _WordCounter:
    identity: ClassVar[dict] = {"adapter": "test-p3-counter", "unit": "tokens"}

    def count(self, text: str) -> int:
        return max(1, len(text.split()))


class _HashAxisEncoder:
    """Deterministic 4-dim encoder mapping each keyword to a distinct cosine direction."""

    def __init__(self):
        self.counter = _WordCounter()
        self.identity = {
            "adapter": "test-p3-encoder",
            "dimension": 4,
            "passage_prefix": "",
            "query_prefix": "",
        }

    def encode(
        self,
        texts,
        *,
        role="passage",
        cache_dir=None,
        cache_queries=False,
        batch_size=4,
        progress=None,
    ):
        del role, cache_dir, cache_queries, batch_size, progress
        vecs = []
        for text in texts:
            low = text.casefold()
            if "quang hợp" in low or "diệp lục" in low:
                raw = [0.95, 0.25, 0.1, 0.0]
            elif "pytago" in low or "tam giác" in low:
                raw = [0.1, 0.95, 0.25, 0.0]
            elif "đạo hàm" in low:
                raw = [0.1, 0.2, 0.95, 0.0]
            else:
                h = sum(ord(c) for c in low)
                raw = [0.1, 0.1, 0.2, 0.9 + (h % 7) * 0.01]
            arr = np.asarray(raw, dtype=np.float32)
            vecs.append(arr / np.linalg.norm(arr))
        return np.stack(vecs), {"count": len(texts)}


class _SpyQdrantClient:
    def __init__(self, inner: QdrantClient):
        self.inner = inner
        self.grouped_calls: list[dict] = []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def query_points_groups(self, **kwargs):
        self.grouped_calls.append(kwargs)
        return self.inner.query_points_groups(**kwargs)


def test_retriever_qdrant_and_load_vectors_false_matches_exact_numpy(tmp_path):
    enc = _HashAxisEncoder()
    gen_id = uuid.uuid4()
    spy = _SpyQdrantClient(QdrantClient(":memory:"))
    qdrant = QdrantCorpusIndex(spy, max_groups=5, overfetch_factor=2, exact_threshold=500)

    # Upload 12 distinct document versions into one Blue/Green Qdrant collection.
    docs = []
    vids = []
    for idx in range(12):
        vid = f"doc-{idx:02d}"
        vids.append(vid)
        if idx == 11:
            body = f"# Tài liệu {idx}\n\nQuang hợp hấp thụ ánh sáng qua sắc tố diệp lục."
        elif idx == 3:
            body = f"# Tài liệu {idx}\n\nĐịnh lý Pytago áp dụng cho tam giác vuông."
        else:
            body = f"# Tài liệu {idx}\n\nNội dung tham khảo tổng quát số {idx}."
        docs.append(TextDocument(source_id=vid, text=body, format="markdown"))

    # Per-version uploads into Qdrant + one combined corpus dir for multi-source reference parity.
    for idx, doc in enumerate(docs):
        per_dir = tmp_path / f"v_{idx}"
        build_corpus([doc], per_dir, encoder=enc, max_tokens=48, batch_size=4)
        manifest = json.loads((per_dir / "manifest.json").read_text("utf-8"))
        manifest["document_version_id"] = doc.source_id
        (per_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        qdrant.upload(per_dir, generation_id=gen_id)

    multi_dir = tmp_path / "multi"
    build_corpus(docs, multi_dir, encoder=enc, max_tokens=48, batch_size=4)

    backend = qdrant.backend(generation_id=gen_id, encoder_profile_id="p3-prof")
    q_ret, _, _ = load_retriever(
        multi_dir,
        encoder=enc,
        dense_backend=backend,
        load_vectors=False,
        config=RetrievalConfig(arms=("dense",), enable_recovery=False),
    )
    exact_ret, _, _ = load_retriever(
        multi_dir,
        encoder=enc,
        config=RetrievalConfig(arms=("dense",), enable_recovery=False),
    )
    assert q_ret.vectors is None
    assert q_ret.dimension == 4

    auth_all = lambda: set(q_ret.children)
    q_res = q_ret.retrieve(SearchRequest("Quang hợp diệp lục là gì?"), authorize=auth_all)
    np_res = exact_ret.retrieve(SearchRequest("Quang hợp diệp lục là gì?"), authorize=auth_all)

    # 12 versions batched by max_groups=5 -> [5, 5, 2], exact=True, group_size=20*2=40.
    assert [c["limit"] for c in spy.grouped_calls] == [5, 5, 2]
    assert all(c["group_size"] == 40 for c in spy.grouped_calls)
    assert all(c["search_params"] == models.SearchParams(exact=True) for c in spy.grouped_calls)
    assert q_res["ranked_child_ids"][0] == np_res["ranked_child_ids"][0]
    assert set(q_res["ranked_child_ids"][:5]) == set(np_res["ranked_child_ids"][:5])

    # Extra overfetched / non-eligible chunk IDs from dense_backend are filtered safely without raising.
    class _OverfetchBackend:
        identity: ClassVar[dict] = {"type": "overfetch-stub"}

        def search(self, query_vector, *, document_version_ids, limit):
            del query_vector, document_version_ids, limit
            valid_cid = q_ret.row_ids[0]
            return [("unknown-held-chunk", 0.99), (valid_cid, 0.85)]

    overfetch_res = q_ret.retrieve(
        SearchRequest("Quang hợp"),
        authorize=auth_all,
        dense_backend=_OverfetchBackend(),
    )
    assert "unknown-held-chunk" not in overfetch_res["ranked_child_ids"]
    assert q_ret.row_ids[0] in overfetch_res["ranked_child_ids"]

    # seed_selection="mmr" requires dense vectors loaded.
    mmr_ret, _, _ = load_retriever(
        multi_dir,
        encoder=enc,
        dense_backend=backend,
        config=RetrievalConfig(arms=("dense",), seed_selection="mmr", enable_recovery=False),
    )
    assert mmr_ret.vectors is not None
    with pytest.raises(ValueError, match="mmr"):
        load_retriever(
            multi_dir,
            encoder=enc,
            dense_backend=backend,
            load_vectors=False,
            config=RetrievalConfig(arms=("dense",), seed_selection="mmr", enable_recovery=False),
        )


def test_lexical_cache_precompute_and_single_unmatched_ascii_mixed_accent(tmp_path):
    enc = _HashAxisEncoder()
    doc = (
        "# Sinh học\n\n"
        "Quang hợp là quá trình diệp lục hấp thụ ánh sáng ở thực vật xanh.\n\n"
        "# Toán học\n\n"
        "Phương trình bậc hai một ẩn có biệt thức delta.\n\n"
        "# Ghi chú\n\n"
        "Hãy tìm cách giải phù hợp.\n"
    )
    cdir = tmp_path / "lex"
    build_corpus([TextDocument("doc-lex", doc)], cdir, encoder=enc, max_tokens=48)
    ret, _, _ = load_retriever(
        cdir,
        encoder=enc,
        config=RetrievalConfig(arms=("lexical",), enable_recovery=False),
    )
    assert ret._lexical_index.cache_info().maxsize == 32
    assert set(ret.children) <= set(ret._child_anchors)
    assert set(ret.children) <= set(ret._child_section_topics)
    assert isinstance(ret._by_source_relation, dict)

    auth = lambda: set(ret.children)
    # Single unmatched ASCII token ("hop") in mixed-accent query triggers folded rescue.
    mixed = ret.retrieve(SearchRequest("Quang hop ở thực vật"), authorize=auth)
    assert mixed["trace"]["passes"][0]["accent_fallback"][0]["applied"] is True
    assert "Quang hợp" in ret.children[mixed["ranked_child_ids"][0]]["text"]

    # Accented OOV ("tím") and common level-tone ("hai") do NOT false-fold.
    oov = ret.retrieve(SearchRequest("màu tím"), authorize=auth)
    assert oov["trace"]["passes"][0]["accent_fallback"] == []
    assert oov["ranked_child_ids"] == []
    level = ret.retrieve(SearchRequest("Phương trình bậc hai"), authorize=auth)
    assert level["trace"]["passes"][0]["accent_fallback"] == []


def test_shorthand_and_anaphoric_helpers_opt_in():
    assert expand_vietnamese_shorthand("Tìm ct và pthh ntn?") == "Tìm công thức và phương trình hóa học như thế nào?"
    assert has_anaphoric_reference("Giải thích điều đó đi") is True
    assert has_anaphoric_reference("Ở đây có những công thức nào") is False
    assert should_use_context_hint("Nó tính thế nào?", "Hàm số bậc hai") is True
    assert should_use_context_hint("Quang hợp là gì?", "Lịch sử nhà Trần và chiến thắng Bạch Đằng") is False

    req = SearchRequest("Tìm ct tính thể tích")
    assert make_plan(req)["raw_queries"] == ["Tìm ct tính thể tích"]
    expanded_plan = make_plan(req, expand_shorthand=True)
    assert expanded_plan["raw_queries"] == [
        "Tìm ct tính thể tích",
        "Tìm công thức tính thể tích",
    ]
