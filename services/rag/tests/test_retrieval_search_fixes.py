"""Regressions for retrieval, search, ranking, and packing fixes."""

from pathlib import Path
from typing import ClassVar

import numpy as np
import pytest
from rag.chunking import chunk_text
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.packing.continuation_context import extend_continuations
from rag.packing.retrieval_context import expand_context
from rag.retrieval.corpus import load_retriever
from rag.retrieval.retrieval import RetrievalConfig
from rag.search.retrieval_bridge import bridge_terms
from rag.search.retrieval_lexical import FieldedBM25, normalize_vi_orthography
from rag.search.retrieval_plan import SearchRequest, terms
from rag.search.text_reranking import OnnxCrossEncoder, PairBudgetError

from test_rag_core import FakeEncoder, WordCounter


def test_context_hint_with_accents_does_not_disable_accent_fallback(tmp_path):
    doc = (
        "# Chương 1. Tam giác vuông\n\n"
        "Định lý Pytago phát biểu bình phương cạnh huyền bằng tổng bình phương hai cạnh góc vuông.\n\n"
        "# Chương 2. Hàm số\n\n"
        "Đồ thị hàm số bậc nhất là một đường thẳng.\n"
    )
    encoder = FakeEncoder()
    build_corpus([TextDocument("doc", doc)], tmp_path, encoder=encoder, max_tokens=64)
    retriever = load_retriever(
        tmp_path,
        encoder=encoder,
        config=RetrievalConfig(arms=("lexical", "section"), enable_recovery=False),
    )[0]
    res = retriever.retrieve(
        SearchRequest("dinh ly pytago canh huyen", context_hint="Chương 1: Hình học"),
        authorize=lambda: set(retriever.children),
    )
    accent_info = res["trace"]["passes"][0]["accent_fallback"][0]
    assert accent_info["applied"] is True
    assert "Pytago" in retriever.children[res["ranked_child_ids"][0]]["text"]


def test_mixed_accent_query_triggers_fallback_without_false_folding(tmp_path):
    doc = (
        "# Hình học\n\n"
        "Tam giác vuông có một góc bằng 90 độ.\n\n"
        "# Từ vựng\n\n"
        "Hãy tìm cách giải ngắn gọn nhất cho bài toán.\n"
    )
    encoder = FakeEncoder()
    build_corpus([TextDocument("doc", doc)], tmp_path, encoder=encoder, max_tokens=64)
    retriever = load_retriever(
        tmp_path,
        encoder=encoder,
        config=RetrievalConfig(arms=("lexical",), enable_recovery=False),
    )[0]
    mixed = retriever.retrieve(
        SearchRequest("Định lý về tam giac vuong"),
        authorize=lambda: set(retriever.children),
    )
    assert mixed["trace"]["passes"][0]["accent_fallback"][0]["applied"] is True
    assert "Tam giác vuông" in retriever.children[mixed["ranked_child_ids"][0]]["text"]

    # Explicitly accented OOV token ("tím") must NOT falsely fold to "tìm".
    explicit_accented = retriever.retrieve(
        SearchRequest("màu tím"),
        authorize=lambda: set(retriever.children),
    )
    assert explicit_accented["trace"]["passes"][0]["accent_fallback"] == []
    assert explicit_accented["ranked_child_ids"] == []


def test_fielded_bm25_body_bigrams_boost_exact_phrase_without_polluting_fields():
    rows = [
        {
            "id": "scattered",
            "index_body": "Phương pháp giải bài tập tổng hợp và quá trình ôn tập chương.",
            "text": "Phương pháp giải bài tập tổng hợp và quá trình ôn tập chương.",
            "section_path": [],
        },
        {
            "id": "phrase",
            "index_body": "Giải phương trình bậc hai một ẩn theo công thức nghiệm.",
            "text": "Giải phương trình bậc hai một ẩn theo công thức nghiệm.",
            "section_path": [],
        },
    ]
    bm25 = FieldedBM25(rows)
    ranked = bm25.rank("phương trình")
    assert ranked[0][0] == "phrase"
    # Pure unigram contract in fields["body"] stays intact for bridge/probe callers.
    assert not any("\u241f" in term for term in bm25.fields["body"][2])
    assert isinstance(bridge_terms(bm25, rows[1]["index_body"], "phương trình", limit=3), list)


def test_smart_recovery_skips_redundant_pass2_for_absent_anchor_or_small_pool(tmp_path):
    class CountingReranker:
        identity: ClassVar = {"kind": "counting_reranker"}

        def __init__(self):
            self.calls = 0

        def score(self, _query, texts):
            self.calls += 1
            return np.linspace(1.0, 0.1, num=len(texts), dtype=np.float32), {"items": len(texts)}

    doc = "\n\n".join(
        f"# Luyện tập\n\n{i}. Nội dung bài tập số {i} về phương trình bậc nhất."
        for i in range(1, 6)
    )
    encoder = FakeEncoder()
    build_corpus([TextDocument("doc", doc)], tmp_path, encoder=encoder, max_tokens=48)
    reranker = CountingReranker()
    retriever = load_retriever(
        tmp_path,
        encoder=encoder,
        reranker=reranker,
        config=RetrievalConfig(recall_per_arm=20, fusion_limit=20, rerank_limit=20, seed_limit=5),
    )[0]
    # Absent anchor ("bài 99") cannot be found by widening depth when structure searched all eligible.
    res = retriever.retrieve(
        SearchRequest("bài 99"),
        authorize=lambda: set(retriever.children),
    )
    assert len(res["trace"]["passes"]) == 1
    assert reranker.calls == 1

    # Large pool with missing facet & saturated arm still triggers recovery pass 2.
    big_doc = "# Tổng hợp\n\n" + "\n\n".join(
        f"Đoạn {i} trình bày khái niệm cơ bản về hàm số và đồ thị." for i in range(40)
    ) + "\n\nĐoạn cuối nhắc tới định lý Vi-ét đặc biệt.\n"
    big_dir = tmp_path / "big"
    build_corpus([TextDocument("big", big_doc)], big_dir, encoder=encoder, max_tokens=24)
    big_ret = load_retriever(
        big_dir,
        encoder=encoder,
        config=RetrievalConfig(
            recall_per_arm=2,
            fusion_limit=4,
            rerank_limit=4,
            seed_limit=1,
            neighbor_radius=0,
        ),
    )[0]
    big_res = big_ret.retrieve(
        SearchRequest("hàm số", facets=("hàm số", "Vi-ét")),
        authorize=lambda: set(big_ret.children),
    )
    assert len(big_res["trace"]["passes"]) == 2


def test_reranker_retries_raw_query_on_pair_budget_and_cross_encoder_accepts_8192(tmp_path):
    class BudgetReranker:
        identity: ClassVar = {"kind": "budget_reranker"}

        def __init__(self, limit_chars: int):
            self.limit_chars = limit_chars
            self.queries = []

        def score(self, query, texts):
            self.queries.append(query)
            if any(len(query) + len(t) > self.limit_chars for t in texts):
                raise PairBudgetError("pair exceeds budget")
            return np.arange(len(texts), 0, -1, dtype=np.float32), {"items": len(texts)}

    doc = "# Mục 1\n\nQuang hợp chuyển hóa năng lượng ánh sáng thành năng lượng hóa học.\n"
    encoder = FakeEncoder()
    build_corpus([TextDocument("doc", doc)], tmp_path, encoder=encoder, max_tokens=64)

    # 1) context_hint pushes pair over limit -> retries cleanly with raw_query.
    reranker = BudgetReranker(limit_chars=120)
    retriever = load_retriever(
        tmp_path,
        encoder=encoder,
        reranker=reranker,
        config=RetrievalConfig(enable_recovery=False),
    )[0]
    res = retriever.retrieve(
        SearchRequest("quang hợp là gì", context_hint="Ghi chú ngữ cảnh rất dài " * 8),
        authorize=lambda: set(retriever.children),
    )
    rerank_trace = res["trace"]["passes"][0]["rerank"]
    assert rerank_trace["status"] == "applied"
    assert rerank_trace["used_raw_query"] is True
    assert len(reranker.queries) == 2

    # 2) Even raw_query overflows -> falls back cleanly to RRF.
    strict_reranker = BudgetReranker(limit_chars=10)
    strict_ret = load_retriever(
        tmp_path,
        encoder=encoder,
        reranker=strict_reranker,
        config=RetrievalConfig(enable_recovery=False),
    )[0]
    strict_res = strict_ret.retrieve(
        SearchRequest("quang hợp là gì"),
        authorize=lambda: set(strict_ret.children),
    )
    assert strict_res["trace"]["passes"][0]["rerank"]["status"] == "failed_fallback_rrf"

    # 3) OnnxCrossEncoder validates max_tokens up to 8192 (and rejects > 8192).
    with pytest.raises(ValueError, match="8..8192"):
        OnnxCrossEncoder(
            Path("missing.onnx"),
            Path("missing.json"),
            provenance={"repo": "r", "revision": "1", "variant": "fp32"},
            max_tokens=8193,
        )


def test_shared_query_vector_cache_encodes_once_across_retrievers(tmp_path):
    class QueryCountingEncoder(FakeEncoder):
        def __init__(self):
            self.query_encode_calls = 0

        def encode(self, texts, **kwargs):
            if kwargs.get("role") == "query":
                self.query_encode_calls += 1
            return super().encode(texts, **kwargs)

    enc = QueryCountingEncoder()
    d1, d2 = tmp_path / "d1", tmp_path / "d2"
    build_corpus([TextDocument("a", "# A\n\nNội dung toán học về ma trận.\n")], d1, encoder=enc, max_tokens=64)
    build_corpus([TextDocument("b", "# B\n\nNội dung vật lý về dao động.\n")], d2, encoder=enc, max_tokens=64)

    r1 = load_retriever(d1, encoder=enc, config=RetrievalConfig(enable_recovery=False))[0]
    r2 = load_retriever(d2, encoder=enc, config=RetrievalConfig(enable_recovery=False))[0]

    shared_cache = {}
    out1 = r1.retrieve(SearchRequest("ma trận"), authorize=lambda: set(r1.children), query_vector_cache=shared_cache)
    out2 = r2.retrieve(SearchRequest("ma trận"), authorize=lambda: set(r2.children), query_vector_cache=shared_cache)
    assert enc.query_encode_calls == 1
    assert out1["trace"]["query_embeddings_computed"] == 1
    assert out2["trace"]["query_embeddings_computed"] == 0

    # include_trace=False preserves identical ranking & packed items.
    fast_out = r1.retrieve(
        SearchRequest("ma trận"),
        authorize=lambda: set(r1.children),
        query_vector_cache=shared_cache,
        include_trace=False,
    )
    assert fast_out["ranked_child_ids"] == out1["ranked_child_ids"]
    assert fast_out["context"]["items"] == out1["context"]["items"]


def test_extend_continuations_accepts_context_eligible_atom(tmp_path):
    formula = "$$\n" + " + ".join(f"x_{i}" for i in range(40)) + "\n$$"
    # Unfinished prose leading into the rest of the sentence before an oversized formula atom.
    text = (
        "# Mục\n\n"
        "Ta xét biểu thức chưa kết thúc là "
        + "giá trị đại số liên quan đến " * 4
        + "tổng cuối cùng.\n\n"
        + formula
        + "\n"
    )
    bundle = chunk_text(text, source_id="s", counter=WordCounter(), max_tokens=28)
    assert bundle["report"]["pass"], bundle["report"]["errors"]
    eligible = [c for c in bundle["children"] if c["retrieval_eligible"]]
    held = [c for c in bundle["children"] if c["context_eligible"]]
    assert held
    every = {c["id"] for c in bundle["children"]}
    base = expand_context(bundle, [eligible[0]["id"]], allowed_child_ids=every, counter=WordCounter(), max_tokens=400, mode="child")
    extended = extend_continuations(bundle, base, allowed_child_ids=every, counter=WordCounter(), max_tokens=400)
    assert extended["continuation_extension"]["applied_count"] >= 1
    assert "tổng cuối cùng." in extended["context"]

    # End-to-end through TextRetriever with extend_continuations=True and packing_allowed.
    enc = FakeEncoder()
    build_corpus([TextDocument("doc", text)], tmp_path, encoder=enc, max_tokens=28)
    retriever = load_retriever(
        tmp_path,
        encoder=enc,
        config=RetrievalConfig(
            extend_continuations=True,
            seed_limit=1,
            neighbor_radius=0,
            enable_recovery=False,
        ),
    )[0]
    out = retriever.retrieve(
        SearchRequest("biểu thức chưa kết thúc"),
        authorize=lambda: set(retriever.children),
    )
    assert out["context"]["continuation_extension"]["applied_count"] >= 1


def test_normalize_vi_orthography_and_fielded_bm25_and_section_arm(tmp_path):
    equivalent_pairs = [
        ("toạ", "tọa"),
        ("hoá", "hóa"),
        ("hoà", "hòa"),
        ("thoả", "thỏa"),
        ("thuỷ", "thủy"),
        ("luỹ", "lũy"),
        ("tuỳ", "tùy"),
        ("oà", "òa"),
        ("oè", "òe"),
        ("uý", "úy"),
        ("TOẠ", "TỌA"),
        ("lí", "lý"),
        ("kĩ", "kỹ"),
        ("tỉ", "tỷ"),
        ("kí", "ký"),
        ("kì", "kỳ"),
        ("mĩ", "mỹ"),
        ("qui", "quy"),
        ("quí", "quý"),
        ("quĩ", "quỹ"),
        ("sĩ", "sỹ"),
    ]
    for old_form, new_form in equivalent_pairs:
        assert normalize_vi_orthography(old_form) == normalize_vi_orthography(new_form)

    distinct_pairs = [
        ("tòa", "tọa"),
        ("hòa", "hóa"),
        ("hòa", "họa"),
        ("kì", "kí"),
        ("kĩ", "kỉ"),
    ]
    for a, b in distinct_pairs:
        assert normalize_vi_orthography(a) != normalize_vi_orthography(b)

    assert normalize_vi_orthography("café") == "café"
    assert normalize_vi_orthography("y1/y2") == "y1/y2"
    assert normalize_vi_orthography("x2") == "x2"
    # Cross-service contract: retrieval_plan.terms() must stay unmodified.
    assert terms("tọa độ định lý") == ["tọa", "độ", "định", "lý"]

    rows = [
        {
            "id": "sgk_old",
            "index_body": "Hệ trục toạ độ Oxyz và định lí cộng góc, kĩ thuật tính tỉ số hai đoạn thẳng.",
            "text": "Hệ trục toạ độ Oxyz và định lí cộng góc, kĩ thuật tính tỉ số hai đoạn thẳng.",
            "section_path": ["Hệ trục toạ độ và định lí"],
        },
        {
            "id": "other",
            "index_body": "Phương trình bậc nhất một ẩn và đồ thị đường thẳng.",
            "text": "Phương trình bậc nhất một ẩn và đồ thị đường thẳng.",
            "section_path": ["Hàm số bậc nhất"],
        },
    ]
    bm25 = FieldedBM25(rows)
    ranked = bm25.rank("tọa độ định lý kỹ thuật tỷ số")
    assert ranked[0][0] == "sgk_old"
    assert bm25.matched_term_count("tọa độ định lý kỹ thuật tỷ số") == 8
    folded_bm25 = FieldedBM25(rows, fold_accents=True)
    assert folded_bm25.matched_term_count("dinh ly ky thuat ty so qui tac") >= 5

    doc = (
        "# Hệ trục toạ độ và định lí\n\n"
        "Kĩ thuật tính tỉ số đoạn thẳng và bài toán hoá học liên quan thuỷ lực.\n\n"
        "# Hàm số bậc nhất\n\n"
        "Đồ thị hàm số bậc nhất là đường thẳng.\n"
    )
    encoder = FakeEncoder()
    build_corpus([TextDocument("doc", doc)], tmp_path, encoder=encoder, max_tokens=64)

    for arms in (("lexical",), ("section",), ("lexical", "section")):
        retriever = load_retriever(
            tmp_path,
            encoder=encoder,
            config=RetrievalConfig(arms=arms, enable_recovery=False),
        )[0]
        res = retriever.retrieve(
            SearchRequest("tọa độ định lý kỹ thuật tỷ số hóa học thủy lực"),
            authorize=lambda r=retriever: set(r.children),
        )
        assert res["ranked_child_ids"]
        top_child = retriever.children[res["ranked_child_ids"][0]]
        assert "toạ độ" in top_child["search_text"]
        assert "Kĩ thuật tính tỉ số" in top_child["text"]
        assert res["trace"]["passes"][0]["accent_fallback"] == []


def test_opt_in_lexical_folded_boost_default_off_and_ocr_rescue(tmp_path):
    assert RetrievalConfig().lexical_folded_boost == 0.0
    for bad in (-0.1, 1.1, True, float("nan")):
        with pytest.raises(ValueError, match="lexical_folded_boost"):
            RetrievalConfig(lexical_folded_boost=bad)

    doc = (
        "# Thiết bị phần cứng\n\n"
        "Hệ thống két nói các thiết bị trong phòng thí nghiệm.\n\n"
        "# Tổng quan hệ thống\n\n"
        "Tổng quan kiến trúc lưu trữ dữ liệu.\n"
    )
    encoder = FakeEncoder()
    build_corpus([TextDocument("doc", doc)], tmp_path, encoder=encoder, max_tokens=64)

    off_retriever = load_retriever(
        tmp_path,
        encoder=encoder,
        config=RetrievalConfig(arms=("lexical",), enable_recovery=False),
    )[0]
    off_res = off_retriever.retrieve(
        SearchRequest("kết nối"),
        authorize=lambda: set(off_retriever.children),
    )
    assert off_res["ranked_child_ids"] == []
    assert off_res["trace"]["passes"][0]["accent_fallback"] == []

    on_retriever = load_retriever(
        tmp_path,
        encoder=encoder,
        config=RetrievalConfig(arms=("lexical",), enable_recovery=False, lexical_folded_boost=0.25),
    )[0]
    on_res = on_retriever.retrieve(
        SearchRequest("kết nối"),
        authorize=lambda: set(on_retriever.children),
    )
    assert len(on_res["ranked_child_ids"]) == 1
    assert "két nói" in on_retriever.children[on_res["ranked_child_ids"][0]]["text"]

    # When accent_fallback is False, lexical_folded_boost must not trigger accent_fallback.
    no_fallback_ret = load_retriever(
        tmp_path,
        encoder=encoder,
        config=RetrievalConfig(
            arms=("lexical",), enable_recovery=False, accent_fallback=False, lexical_folded_boost=0.25
        ),
    )[0]
    no_fallback_res = no_fallback_ret.retrieve(
        SearchRequest("ket noi"),
        authorize=lambda: set(no_fallback_ret.children),
    )
    assert no_fallback_res["trace"]["passes"][0]["accent_fallback"] == []
    assert no_fallback_res["ranked_child_ids"]

    # Equal-length exact accent match outranks OCR typo even with boost enabled.
    tie_dir = tmp_path / "tie"
    tie_doc = (
        "# Kênh 1\n\nHệ thống két nói thiết bị đo.\n\n"
        "# Kênh 2\n\nHệ thống kết nối thiết bị đo.\n"
    )
    build_corpus([TextDocument("tie", tie_doc)], tie_dir, encoder=encoder, max_tokens=64)
    tie_ret = load_retriever(
        tie_dir,
        encoder=encoder,
        config=RetrievalConfig(arms=("lexical",), enable_recovery=False, lexical_folded_boost=0.25),
    )[0]
    tie_res = tie_ret.retrieve(
        SearchRequest("kết nối thiết bị đo"),
        authorize=lambda: set(tie_ret.children),
    )
    assert len(tie_res["ranked_child_ids"]) == 2
    assert "kết nối" in tie_ret.children[tie_res["ranked_child_ids"][0]]["text"]


def test_source_quote_enums_duplicate_quote_span_fallback():
    from rag.citations.source_quotes import source_quote_enums

    prefix = "Định nghĩa cơ bản. "
    body = "Hàm số đồng biến trên khoảng đang xét."
    text = prefix + body + "\n\n" + body
    # Second occurrence has valid source_spans; first occurrence lies outside spans.
    first_end = len(prefix) + len(body)
    second_start = len(prefix) + len(body) + 2
    ev = [
        {
            "id": "S1",
            "text": text,
            "record": {
                "source_id": "doc",
                "text": text,
                "source_spans": [
                    {"start": 0, "end": len(prefix.strip()), "source_start": 0, "source_end": len(prefix.strip())},
                    {"start": second_start, "end": len(text), "source_start": first_end, "source_end": first_end + len(body)},
                ],
            },
        }
    ]
    enums = source_quote_enums(ev)
    assert body in enums["S1"]


def test_neighbor_context_fast_bounds_matches_exact_local_tokenizer(tmp_path):
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import Whitespace
    from rag.chunking.token_budget import LocalTokenizer
    from rag.packing.neighbor_context import neighbor_context

    vocab = {"<unk>": 0, "<pad>": 1}
    words = [
        "toán", "học", "lớp", "10", "phương", "trình", "đồ", "thị", "hàm", "số",
        "nghiệm", "bài", "tập", "ví", "dụ", "đoạn", "văn", "mẫu", "s1", "child",
    ]
    for idx, w in enumerate(words, 2):
        vocab[w] = idx
    tok = Tokenizer(WordLevel(vocab=vocab, unk_token="<unk>"))
    tok.pre_tokenizer = Whitespace()
    tok_path = tmp_path / "tok.json"
    tok.save(str(tok_path))

    real_counter = LocalTokenizer(tok_path)

    class ReferenceCounter:
        identity = {"kind": "reference_exact", "unit": "tokens"}

        def count(self, text: str) -> int:
            return real_counter.count(text)

    children = {}
    child_ids = []
    for i in range(6):
        cid = f"child_{i}"
        child_ids.append(cid)
        text = " ".join(words[2 + (i % 6) : 12 + (i % 4)])
        children[cid] = {
            "id": cid,
            "source_id": "s1",
            "section_path": [],
            "text": text,
            "search_text": text,
            "parent_id": "p1",
            "parent_start": i * 50,
            "parent_end": (i + 1) * 50,
            "source_spans": [{"start": 0, "end": len(text), "source_start": i * 50, "source_end": i * 50 + len(text)}],
            "retrieval_eligible": True,
        }
    parent_text = "".join(children[cid]["text"] for cid in child_ids)
    parents = {"p1": {"id": "p1", "source_id": "s1", "section_path": [], "text": parent_text, "source_spans": [], "child_ids": child_ids}}
    eligible = set(child_ids)
    token_map = {cid: real_counter.count(children[cid]["search_text"]) for cid in child_ids}

    for budget in (35, 65, 120):
        fast = neighbor_context(
            children, parents, [child_ids[1], child_ids[4]], eligible,
            counter=real_counter, max_tokens=budget, radius=1, child_token_counts=token_map,
        )
        exact = neighbor_context(
            children, parents, [child_ids[1], child_ids[4]], eligible,
            counter=ReferenceCounter(), max_tokens=budget, radius=1,
        )
        assert [it["id"] for it in fast["items"]] == [it["id"] for it in exact["items"]]
        assert [it["text"] for it in fast["items"]] == [it["text"] for it in exact["items"]]
        assert fast["budget_count"] == exact["budget_count"]


def test_p1_retrieval_search_packing_and_claim_verification_regressions(tmp_path):
    import json
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import Whitespace
    from rag.chunking.token_budget import LocalTokenizer
    from rag.packing.neighbor_context import neighbor_context
    from rag.retrieval.retrieval import AccessChangedError, TextRetriever, _authorization
    from rag.search.passage_rank import PassageBM25

    # 1) _authorization preserves AccessChangedError instead of downgrading to PermissionError.
    def revoking_cb():
        raise AccessChangedError("grants changed")

    with pytest.raises(AccessChangedError):
        _authorization(revoking_cb, {"c1"})

    # 2) Properly accented Vietnamese query with level-tone words ("hai", "bao") must NOT fall back to folded BM25,
    #    and fold_accents=True matches unaccented i-queries ("vat li", "ti le", "ki hieu") against accented docs.
    doc = (
        "# Chương 1. Vật lí và tỉ lệ\n\n"
        "Phương trình bậc 2 có nghiệm kép. Định luật vật lí dùng kí hiệu và tỉ lệ.\n\n"
        "# Chương 2. Khác\n\n"
        "Cảng hải phòng và báo cáo tài chính.\n"
    )
    enc = FakeEncoder()
    build_corpus([TextDocument("doc", doc)], tmp_path / "c1", encoder=enc, max_tokens=64)
    ret = load_retriever(
        tmp_path / "c1",
        encoder=enc,
        config=RetrievalConfig(arms=("lexical",), enable_recovery=False),
    )[0]
    accented = ret.retrieve(
        SearchRequest("Phương trình bậc hai có bao nhiêu nghiệm?"),
        authorize=lambda: set(ret.children),
    )
    assert accented["trace"]["passes"][0]["accent_fallback"] == []

    folded = FieldedBM25(list(ret.children.values()), fold_accents=True)
    for unaccented_q in ("vat li", "ti le", "ki hieu"):
        assert folded.rank(unaccented_q), f"expected hit for {unaccented_q}"

    # 3) PassageBM25(bigrams=False) must NOT construct or score bigram_field.
    pbm = PassageBM25(
        [
            {"id": "c1", "text": "toan hoc co ban", "section_path": []},
            {"id": "c2", "text": "toan co ban hoc", "section_path": []},
        ],
        fold_accents=False,
        bigrams=False,
    )
    assert pbm.bigram_field is None
    assert dict(pbm.rank("toan hoc"))["c1"] == pytest.approx(dict(pbm.rank("toan hoc"))["c2"])

    # 4) neighbor_context fast_bounds admits a bridging sibling when long context_path merges headers.
    vocab = {"<unk>": 0, "<pad>": 1}
    words = [f"w{i}" for i in range(30)]
    for idx, w in enumerate(words, 2):
        vocab[w] = idx
    tok = Tokenizer(WordLevel(vocab=vocab, unk_token="<unk>"))
    tok.pre_tokenizer = Whitespace()
    tok_path = tmp_path / "tok_bridge.json"
    tok.save(str(tok_path))
    real_counter = LocalTokenizer(tok_path)

    class RefCounter:
        identity = {"kind": "ref", "unit": "tokens"}

        def count(self, text: str) -> int:
            return real_counter.count(text)

    heading = f"# {' '.join(words[:12])}\n\n## {' '.join(words[12:24])}\n\n"
    body = f"{' '.join(words[24:28])}. {' '.join(words[2:20])}. {' '.join(words[26:30])}."
    bundle = chunk_text(heading + body, source_id="s1", counter=real_counter, max_tokens=45)
    c_nodes = {c["id"]: c for c in bundle["children"]}
    p_nodes = {p["id"]: p for p in bundle["parents"]}
    c_ids = [c["id"] for c in bundle["children"]]
    assert len(c_ids) == 3
    unmerged = neighbor_context(
        c_nodes, p_nodes, [c_ids[0], c_ids[2]], set(c_ids), counter=RefCounter(), max_tokens=500, radius=0
    )
    unmerged_budget = unmerged["budget_count"]
    fast_merged = neighbor_context(
        c_nodes, p_nodes, [c_ids[0], c_ids[2]], set(c_ids), counter=real_counter, max_tokens=unmerged_budget, radius=1
    )
    assert c_ids[1] in fast_merged["added_neighbor_child_ids"]
    assert fast_merged["budget_count"] <= unmerged_budget


def _make_valid_parent_and_child(cid, pid, text, source_id="s1", *, context_refs=(), quality_warnings=()):
    import hashlib

    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    span = {
        "start": 0,
        "end": len(text),
        "source_start": 0,
        "source_end": len(text),
        "text_sha256": digest,
    }
    child = {
        "id": cid,
        "source_id": source_id,
        "section_path": [],
        "context_path": [],
        "text": text,
        "search_text": text,
        "parent_id": pid,
        "parent_start": 0,
        "parent_end": len(text),
        "source_spans": [dict(span)],
        "retrieval_eligible": True,
        "context_eligible": False,
        **({"context_refs": list(context_refs)} if context_refs else {}),
        **({"quality_warnings": list(quality_warnings)} if quality_warnings else {}),
    }
    parent = {
        "id": pid,
        "source_id": source_id,
        "section_path": [],
        "context_path": [],
        "text": text,
        "source_spans": [dict(span)],
        "child_ids": [cid],
    }
    return child, parent


def test_fixed_point_eligible_with_context_and_neighbor_and_passage_guards(monkeypatch):
    from rag.chunking.chunk_views import eligible_with_context
    from rag.packing import neighbor_context as nc_mod
    from rag.packing import passage_context as pc_mod

    # 1) Transitive chain A -> B -> C where C is disallowed: fixed-point drops both B and A.
    c_c, p_c = _make_valid_parent_and_child("cC", "pC", "Đoạn C gốc.")
    c_b, p_b = _make_valid_parent_and_child(
        "cB", "pB", "Đoạn B tham chiếu C.",
        context_refs=[{"parent_id": "pC", "start": 0, "end": len(c_c["text"]), "role": "shared_passage"}],
    )
    c_a, p_a = _make_valid_parent_and_child(
        "cA", "pA", "Đoạn A tham chiếu B.",
        context_refs=[{"parent_id": "pB", "start": 0, "end": len(c_b["text"]), "role": "shared_passage"}],
    )
    children = {"cA": c_a, "cB": c_b, "cC": c_c}
    parents = {"pA": p_a, "pB": p_b, "pC": p_c}

    assert eligible_with_context(children, parents, {"cA", "cB", "cC"}) == {"cA", "cB", "cC"}
    assert eligible_with_context(children, parents, {"cA", "cB"}) == set()

    # 2) neighbor_context with valid seed S beside neighbor A (A -> B -> C with C disallowed)
    #    must filter eligible to a fixed point AND guard compact() against ValueError.
    import hashlib

    s_text = "Đoạn S hợp lệ."
    a_text = "Đoạn A nối tiếp."
    p_sa_text = s_text + a_text
    c_s_span = {
        "start": 0, "end": len(s_text), "source_start": 0, "source_end": len(s_text),
        "text_sha256": hashlib.sha256(s_text.encode("utf-8")).hexdigest(),
    }
    c_a_span = {
        "start": 0, "end": len(a_text), "source_start": len(s_text), "source_end": len(p_sa_text),
        "text_sha256": hashlib.sha256(a_text.encode("utf-8")).hexdigest(),
    }
    p_sa_span = {
        "start": 0, "end": len(p_sa_text), "source_start": 0, "source_end": len(p_sa_text),
        "text_sha256": hashlib.sha256(p_sa_text.encode("utf-8")).hexdigest(),
    }
    c_s = {
        "id": "cS", "source_id": "s1", "section_path": [], "context_path": [],
        "text": s_text, "search_text": s_text, "parent_id": "pSA",
        "parent_start": 0, "parent_end": len(s_text),
        "source_spans": [c_s_span], "retrieval_eligible": True, "context_eligible": False,
    }
    c_a_sib = {
        "id": "cA", "source_id": "s1", "section_path": [], "context_path": [],
        "text": a_text, "search_text": a_text, "parent_id": "pSA",
        "parent_start": len(s_text), "parent_end": len(p_sa_text),
        "source_spans": [c_a_span], "retrieval_eligible": True, "context_eligible": False,
        "context_refs": [{"parent_id": "pB", "start": 0, "end": len(c_b["text"]), "role": "shared_passage"}],
    }
    p_sa = {
        "id": "pSA", "source_id": "s1", "section_path": [], "context_path": [],
        "text": p_sa_text, "source_spans": [p_sa_span], "child_ids": ["cS", "cA"],
    }
    nb_children = {"cS": c_s, "cA": c_a_sib, "cB": c_b, "cC": c_c}
    nb_parents = {"pSA": p_sa, "pB": p_b, "pC": p_c}
    for parent_first in (False, True):
        res = nc_mod.neighbor_context(
            nb_children, nb_parents, ["cS"], {"cS", "cA", "cB"},
            counter=WordCounter(), max_tokens=500, radius=1, parent_first=parent_first,
        )
        assert [it["id"] for it in res["items"]] == ["cS"]

    # Guard compact() raising ValueError even when materialize fails only during expansion.
    orig_nc_mat = nc_mod.materialize

    def fail_on_merged(record, ch, pa, el):
        if len(record.get("child_ids", ())) > 1:
            return None
        return orig_nc_mat(record, ch, pa, el)

    monkeypatch.setattr(nc_mod, "materialize", fail_on_merged)
    c_s2, p_s2 = _make_valid_parent_and_child("cS", "pSA", s_text)
    c_a2 = dict(c_s2, id="cA", text=a_text, search_text=a_text,
                parent_start=len(s_text), parent_end=len(p_sa_text), source_spans=[c_a_span])
    nb_children2 = {"cS": c_s2, "cA": c_a2}
    nb_parents2 = {"pSA": p_sa}
    for parent_first in (False, True):
        res2 = nc_mod.neighbor_context(
            nb_children2, nb_parents2, ["cS"], {"cS", "cA"},
            counter=WordCounter(), max_tokens=500, radius=1, parent_first=parent_first,
        )
        assert [it["id"] for it in res2["items"]] == ["cS"]
    monkeypatch.undo()

    # 3) passage_context guards materialize() returning None on anchor or compact().
    c_keep, p_keep = _make_valid_parent_and_child("keep", "pk", "Quang hợp tạo tinh bột trong lá.")
    c_drop, p_drop = _make_valid_parent_and_child("drop", "pd", "Quang hợp xảy ra ở lục lạp.")
    bundle = {"children": [c_keep, c_drop], "parents": [p_keep, p_drop]}
    orig_pc_mat = pc_mod.materialize

    def fail_drop_anchor(record, ch, pa, el):
        if "drop" in record.get("child_ids", ()):
            return None
        return orig_pc_mat(record, ch, pa, el)

    monkeypatch.setattr(pc_mod, "materialize", fail_drop_anchor)
    for strat in ("bm25", "rank_lexical", "rank_lexical_density"):
        packed, ptrace = pc_mod.passage_context(
            bundle, ["drop", "keep"], query="quang hợp", allowed_child_ids={"drop", "keep"},
            counter=WordCounter(), max_tokens=200, strategy=strat,
        )
        assert packed is not None
        assert packed["selected_child_ids"] == ["keep"]
        assert ptrace["fallback_reason"] is None

    # If compact() returns None on all candidates, passage_context fails closed cleanly.
    p_a_text = "Quang hợp tạo tinh bột trong lá."
    p_b_text = "Diệp lục hấp thụ ánh sáng mặt trời."
    c_two, p_two = _make_valid_parent_and_child("keep2", "pk2", f"{p_a_text}\n\n{p_b_text}")
    two_bundle = {"children": [c_two], "parents": [p_two]}
    monkeypatch.setattr(
        pc_mod,
        "materialize",
        lambda rec, ch, pa, el: (
            None
            if len(rec.get("text", "")) > max(len(p_a_text), len(p_b_text)) + 4
            else orig_pc_mat(rec, ch, pa, el)
        ),
    )
    packed_none, trace_none = pc_mod.passage_context(
        two_bundle, ["keep2"], query="quang hợp", allowed_child_ids={"keep2"},
        counter=WordCounter(), max_tokens=200, paragraph_window=1, strategy="bm25",
    )
    assert packed_none is None
    assert trace_none["fallback_reason"] == "no_passage_fits"


def test_fit_evidence_exhausted_resets_messages_and_tokens():
    from rag.packing.evidence_budget import fit_evidence

    evidence = [{"id": "e1", "text": "alpha beta"}, {"id": "e2", "text": "gamma delta"}]
    build = lambda items: [{"role": "user", "content": "|".join(x["text"] for x in items)}]
    count = lambda msgs: sum(len(m["content"]) for m in msgs)

    exhausted = fit_evidence(
        evidence, build_messages=build, count_messages=count,
        context_tokens=10, max_new_tokens=4, reserve_tokens=2,
    )
    assert exhausted["exhausted"] is True
    assert exhausted["evidence"] == []
    assert exhausted["messages"] is None
    assert exhausted["prompt_tokens"] == 0
    assert exhausted["dropped_evidence_ids"] == ["e2", "e1"]

    empty = fit_evidence(
        [], build_messages=build, count_messages=count,
        context_tokens=10, max_new_tokens=4, reserve_tokens=2,
    )
    assert empty["exhausted"] is False
    assert empty["messages"] is None
    assert empty["prompt_tokens"] == 0


def test_reranker_catches_non_runtime_onnx_exception_and_falls_back(tmp_path):
    class FakeOrtFail(Exception):
        pass

    assert not issubclass(FakeOrtFail, (ValueError, RuntimeError))

    class FailingOrtReranker:
        identity: ClassVar = {"kind": "fake_ort"}

        def score(self, _query, _texts):
            raise FakeOrtFail("ONNX Runtime Fail")

    doc = "# Mục 1\n\nHàm số bậc nhất có đồ thị là đường thẳng.\n"
    enc = FakeEncoder()
    build_corpus([TextDocument("doc", doc)], tmp_path, encoder=enc, max_tokens=64)

    for method, expected_status, expected_flag in (
        ("rrf", "failed_fallback_rrf", "reranker_fallback_rrf"),
        ("relative_score", "failed_fallback_fusion", "reranker_fallback_fusion"),
    ):
        retriever = load_retriever(
            tmp_path,
            encoder=enc,
            reranker=FailingOrtReranker(),
            config=RetrievalConfig(fusion_method=method, enable_recovery=False),
        )[0]
        res = retriever.retrieve(
            SearchRequest("đồ thị hàm số"),
            authorize=lambda r=retriever: set(r.children),
        )
        assert res["trace"]["passes"][0]["rerank"]["status"] == expected_status
        assert res["trace"]["passes"][0]["rerank"]["reason"] == "invalid_output_or_runtime"
        assert expected_flag in res["flags"]
        assert res["context"]["items"]


def test_neighbor_context_fast_bounds_admits_context_ref_neighbors(tmp_path):
    import hashlib
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import Whitespace
    from rag.chunking.token_budget import LocalTokenizer
    from rag.packing.neighbor_context import neighbor_context

    vocab = {"<unk>": 0, "<pad>": 1}
    words = [f"w{i}" for i in range(40)]
    for idx, w in enumerate(words, 2):
        vocab[w] = idx
    tok = Tokenizer(WordLevel(vocab=vocab, unk_token="<unk>"))
    tok.pre_tokenizer = Whitespace()
    tok_path = tmp_path / "tok_ref.json"
    tok.save(str(tok_path))
    real_counter = LocalTokenizer(tok_path)

    class RefCounter:
        identity = {"kind": "ref", "unit": "tokens"}

        def count(self, text: str) -> int:
            return real_counter.count(text)

    # Same-parent table children: header "h" (ref_ids), row "r1" (seed), row "r2" (sibling with context_refs).
    hdr_text = "| " + " ".join(words[:14]) + " |\n| --- |\n"
    r1_text = "| " + " ".join(words[14:18]) + " |\n"
    r2_text = "| " + " ".join(words[18:22]) + " |\n"
    full_tbl = hdr_text + r1_text + r2_text
    h_span = {"start": 0, "end": len(hdr_text), "source_start": 0, "source_end": len(hdr_text),
              "text_sha256": hashlib.sha256(hdr_text.encode("utf-8")).hexdigest()}
    r1_span = {"start": 0, "end": len(r1_text), "source_start": len(hdr_text),
               "source_end": len(hdr_text) + len(r1_text),
               "text_sha256": hashlib.sha256(r1_text.encode("utf-8")).hexdigest()}
    r2_span = {"start": 0, "end": len(r2_text), "source_start": len(hdr_text) + len(r1_text),
               "source_end": len(full_tbl),
               "text_sha256": hashlib.sha256(r2_text.encode("utf-8")).hexdigest()}
    p_span = {"start": 0, "end": len(full_tbl), "source_start": 0, "source_end": len(full_tbl),
              "text_sha256": hashlib.sha256(full_tbl.encode("utf-8")).hexdigest()}
    ref_hdr = [{"parent_id": "pt", "start": 0, "end": len(hdr_text), "role": "table_header", "index": True}]
    tbl_children = {
        "h": {"id": "h", "source_id": "s2", "section_path": [], "context_path": [], "text": hdr_text,
              "search_text": hdr_text, "parent_id": "pt", "parent_start": 0, "parent_end": len(hdr_text),
              "source_spans": [h_span], "retrieval_eligible": True},
        "r1": {"id": "r1", "source_id": "s2", "section_path": [], "context_path": [], "text": r1_text,
               "search_text": hdr_text + "\n\n" + r1_text, "parent_id": "pt",
               "parent_start": len(hdr_text), "parent_end": len(hdr_text) + len(r1_text),
               "source_spans": [r1_span], "retrieval_eligible": True, "context_refs": ref_hdr},
        "r2": {"id": "r2", "source_id": "s2", "section_path": [], "context_path": [], "text": r2_text,
               "search_text": hdr_text + "\n\n" + r2_text, "parent_id": "pt",
               "parent_start": len(hdr_text) + len(r1_text), "parent_end": len(full_tbl),
               "source_spans": [r2_span], "retrieval_eligible": True, "context_refs": ref_hdr},
    }
    tbl_parents = {
        "pt": {"id": "pt", "source_id": "s2", "section_path": [], "context_path": [], "text": full_tbl,
               "source_spans": [p_span], "child_ids": ["h", "r1", "r2"]},
    }
    eligible = {"h", "r1", "r2"}
    token_map = {cid: real_counter.count(tbl_children[cid]["search_text"]) for cid in tbl_children}

    exact_all = neighbor_context(
        tbl_children, tbl_parents, ["r1"], eligible, counter=RefCounter(), max_tokens=500, radius=1,
    )
    assert set(exact_all["added_neighbor_child_ids"]) == {"h", "r2"}
    tight_budget = exact_all["budget_count"]
    seed_only = neighbor_context(
        tbl_children, tbl_parents, ["r1"], eligible, counter=RefCounter(), max_tokens=500, radius=0,
    )
    # Fast bounds without context_ref/ref_ids awareness would overestimate BOTH "h" and "r2".
    assert seed_only["budget_count"] + real_counter.count(hdr_text) - 12 > tight_budget
    assert seed_only["budget_count"] + token_map["r2"] - 12 > tight_budget

    fast_all = neighbor_context(
        tbl_children, tbl_parents, ["r1"], eligible,
        counter=real_counter, max_tokens=tight_budget, radius=1, child_token_counts=token_map,
    )
    assert set(fast_all["added_neighbor_child_ids"]) == {"h", "r2"}
    assert fast_all["budget_count"] <= tight_budget


def test_cross_encoder_passage_context_respects_skip_deadline_and_raw_query_retry(tmp_path, monkeypatch):
    import rag.retrieval.retrieval as ret_mod

    class BudgetCrossEncoder:
        identity: ClassVar = {"kind": "budget_ce"}

        def __init__(self, limit_chars: int):
            self.limit_chars = limit_chars
            self.calls = []

        def score(self, query, texts):
            self.calls.append((query, list(texts)))
            if any(len(query) + len(t) > self.limit_chars for t in texts):
                raise PairBudgetError("pair overflow")
            return np.linspace(1.0, 0.2, num=len(texts), dtype=np.float32), {"items": len(texts)}

    doc = (
        "# Chương 1\n\n"
        "Quang hợp là quá trình thu nhận ánh sáng mặt trời. "
        "Sản phẩm chính là chất hữu cơ và khí oxy.\n"
    )
    enc = FakeEncoder()
    build_corpus([TextDocument("doc", doc)], tmp_path, encoder=enc, max_tokens=64)

    # 1) skip_rerank=True skips cross-encoder in passage_context too.
    spy = BudgetCrossEncoder(limit_chars=500)
    ret = load_retriever(
        tmp_path,
        encoder=enc,
        reranker=spy,
        config=RetrievalConfig(
            context_selection="passages",
            passage_strategy="cross_encoder",
            enable_recovery=False,
        ),
    )[0]
    skipped_res = ret.retrieve(
        SearchRequest("quang hợp"),
        authorize=lambda: set(ret.children),
        skip_rerank=True,
    )
    assert spy.calls == []
    ps_trace = skipped_res["trace"]["passes"][0]["passage_selection"]
    assert ps_trace["status"] == "fallback_chunks"
    assert ps_trace["fallback_reason"] == "skipped_by_caller"
    assert "passage_selection_fallback_chunks" in skipped_res["flags"]

    # 2) soft_deadline_ms exceeded before passage_context skips cross-encoder honestly.
    clock = iter([0.0, 0.0, 0.01, 0.01, 0.01, 0.01])
    monkeypatch.setattr(ret_mod.time, "perf_counter", lambda: next(clock, 1.0))
    deadline_ret = load_retriever(
        tmp_path,
        encoder=enc,
        reranker=spy,
        config=RetrievalConfig(
            context_selection="passages",
            passage_strategy="cross_encoder",
            soft_deadline_ms=5,
            enable_recovery=False,
        ),
    )[0]
    deadline_res = deadline_ret.retrieve(
        SearchRequest("quang hợp"),
        authorize=lambda: set(deadline_ret.children),
    )
    monkeypatch.undo()
    assert spy.calls == []
    dl_trace = deadline_res["trace"]["passes"][0]["passage_selection"]
    assert dl_trace["status"] == "fallback_chunks"
    assert dl_trace["fallback_reason"] == "skipped_soft_deadline"

    # 3) context_hint pushes pair over PairBudgetError -> passage_context retries with raw_query.
    tight_ce = BudgetCrossEncoder(limit_chars=140)
    retry_ret = load_retriever(
        tmp_path,
        encoder=enc,
        reranker=tight_ce,
        config=RetrievalConfig(
            context_selection="passages",
            passage_strategy="cross_encoder",
            enable_recovery=False,
        ),
    )[0]
    retry_res = retry_ret.retrieve(
        SearchRequest("quang hợp", context_hint="Ghi chú ngữ cảnh rất dài " * 8),
        authorize=lambda: set(retry_ret.children),
    )
    retry_trace = retry_res["trace"]["passes"][0]["passage_selection"]
    assert retry_trace["status"] == "applied"
    assert retry_trace["used_raw_query"] is True
    assert any(q == "quang hợp" for q, _ in tight_ce.calls)


def test_medium_packing_and_retrieval_regressions(tmp_path):
    import concurrent.futures
    import json
    import threading
    from rag.chunking.token_budget import contextualize
    from rag.packing.continuation_context import _sentence_ends, extend_continuations
    from rag.packing.passage_context import passage_context
    from rag.retrieval.canonical_harness import _paragraph_windows, build_chunks
    from rag.retrieval.corpus import projection_is_current
    from rag.search.retrieval_plan import facet_supported

    # 1) source_spans are copied and child search_text is recomputed cleanly in expand_context/neighbor_context.
    c1, p1 = _make_valid_parent_and_child("c1", "p1", "Nội dung mẫu.")
    c1["section_path"] = ["Mục A"]
    c1["context_path"] = ["Mục A"]
    c1["search_text"] = "STALE_INDEX_VIEW"
    p1["section_path"] = ["Mục A"]
    p1["context_path"] = ["Mục A"]
    bundle = {"children": [c1], "parents": [p1]}

    for mode in ("child", "parent", "neighbors"):
        ctx = expand_context(bundle, ["c1"], allowed_child_ids={"c1"}, counter=WordCounter(), mode=mode)
        assert ctx["items"][0]["search_text"] == contextualize(["Mục A"], "Nội dung mẫu.")
        ctx["items"][0]["source_spans"][0]["start"] = 999
        assert c1["source_spans"][0]["start"] == 0
        assert p1["source_spans"][0]["start"] == 0

    # 2) passage_context scopes source_quality_warnings to intersecting child_ids only.
    import hashlib

    t0 = "Đoạn đầu hoàn toàn sạch và chính xác."
    t1 = "Đoạn hai có cảnh báo OCR."
    pt = t0 + "\n\n" + t1
    s0 = {"start": 0, "end": len(t0), "source_start": 0, "source_end": len(t0),
          "text_sha256": hashlib.sha256(t0.encode("utf-8")).hexdigest()}
    s1 = {"start": 0, "end": len(t1), "source_start": len(t0) + 2, "source_end": len(pt),
          "text_sha256": hashlib.sha256(t1.encode("utf-8")).hexdigest()}
    sp_p = {"start": 0, "end": len(pt), "source_start": 0, "source_end": len(pt),
            "text_sha256": hashlib.sha256(pt.encode("utf-8")).hexdigest()}
    warn_bundle = {
        "children": [
            {"id": "w0", "source_id": "s", "section_path": [], "context_path": [], "text": t0 + "\n\n",
             "search_text": t0 + "\n\n", "parent_id": "pw", "parent_start": 0, "parent_end": len(t0) + 2,
             "source_spans": [s0], "retrieval_eligible": True},
            {"id": "w1", "source_id": "s", "section_path": [], "context_path": [], "text": t1,
             "search_text": t1, "parent_id": "pw", "parent_start": len(t0) + 2, "parent_end": len(pt),
             "source_spans": [s1], "retrieval_eligible": True, "quality_warnings": ["OCR_LOW_CONFIDENCE"]},
        ],
        "parents": [
            {"id": "pw", "source_id": "s", "section_path": [], "context_path": [], "text": pt,
             "source_spans": [sp_p], "child_ids": ["w0", "w1"]},
        ],
    }
    p_clean, _ = passage_context(
        warn_bundle, ["w0", "w1"], query="hoàn toàn sạch", allowed_child_ids={"w0", "w1"},
        counter=WordCounter(), max_tokens=200, max_passages=1,
    )
    assert p_clean["items"][0]["child_ids"] == ["w0"]
    assert "source_quality_warnings" not in p_clean["items"][0]

    # 3) shared query_vector_cache: read-only vector + thread-safe concurrent count.
    barrier = threading.Barrier(2)

    class ConcurrentEncoder(FakeEncoder):
        def encode(self, texts, **kwargs):
            if kwargs.get("role") == "query":
                barrier.wait(timeout=5)
            return super().encode(texts, **kwargs)

    cdir = tmp_path / "conc"
    build_corpus([TextDocument("doc", "# A\n\nMa trận và dao động điều hòa.\n")], cdir, encoder=FakeEncoder(), max_tokens=64)
    cret = load_retriever(cdir, encoder=ConcurrentEncoder(), config=RetrievalConfig(enable_recovery=False))[0]
    shared_cache = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(cret.retrieve, SearchRequest("ma trận"), authorize=lambda: set(cret.children), query_vector_cache=shared_cache)
        f2 = pool.submit(cret.retrieve, SearchRequest("dao động"), authorize=lambda: set(cret.children), query_vector_cache=shared_cache)
        r1, r2 = f1.result(), f2.result()
    assert r1["trace"]["query_embeddings_computed"] == 1
    assert r2["trace"]["query_embeddings_computed"] == 1
    assert all(not vec.flags.writeable for vec in shared_cache.values())
    with pytest.raises(ValueError):
        next(iter(shared_cache.values()))[0] = 9.0

    # 4) recall_per_arm == 200 does not run a redundant identical pass 2.
    big_205 = "\n\n".join(f"# Mục {i}\n\nĐoạn {i} trình bày về phương trình tuyến tính." for i in range(205))
    b200_dir = tmp_path / "b200"
    build_corpus([TextDocument("doc", big_205)], b200_dir, encoder=FakeEncoder(), max_tokens=48)
    ret200 = load_retriever(
        b200_dir, encoder=FakeEncoder(),
        config=RetrievalConfig(
            arms=("lexical",), recall_per_arm=200, fusion_limit=200,
            rerank_limit=10, seed_limit=5, neighbor_radius=0, enable_recovery=True,
        ),
    )[0]
    assert len(ret200.row_ids) > 200
    res200 = ret200.retrieve(
        SearchRequest("phương trình", facets=("phương trình", "không tồn tại")),
        authorize=lambda: set(ret200.children),
    )
    assert len(res200["trace"]["passes"]) == 1

    # 5) retrieval_plan math flattening & facet_supported orthography/accent folding.
    assert terms("binary_search max_tokens source_id") == ["binary", "search", "max", "tokens", "source", "id"]
    assert terms("y_1 + y_2") == terms("y1 + y2")
    assert terms("AB^2") == terms("AB²") == terms("AB^{2}") == ["ab2"]
    assert terms("m/s^2") == terms("m/s²") == terms("m/s^{2}") == ["m/s2"]
    assert terms(r"\frac{\alpha}{\beta}") == ["α/β", "α", "β"]
    assert terms(r"\frac{\mathbb{R}}{2}") == ["r/2", "r", "2"]
    assert facet_supported("tọa độ", [{"text": "Hệ trục toạ độ Oxyz."}]) is True
    assert facet_supported("tam giac vuong", [{"text": "Tam giác vuông có góc vuông."}]) is False
    assert facet_supported("tam giac vuong", [{"text": "Tam giác vuông có góc vuông."}], fold_accents=True) is True

    fdir = tmp_path / "facets"
    build_corpus(
        [TextDocument("doc", "# Hình\n\nTam giác vuông có một góc vuông.\n\n# Định lí\n\nĐịnh lí Pytago.\n")],
        fdir, encoder=FakeEncoder(), max_tokens=64,
    )
    fret = load_retriever(fdir, encoder=FakeEncoder(), config=RetrievalConfig(arms=("lexical",), enable_recovery=False))[0]
    fres = fret.retrieve(
        SearchRequest("so sanh tam giac vuong va dinh ly pytago"),
        authorize=lambda: set(fret.children),
    )
    assert fres["trace"]["passes"][0]["missing_lexical_facets"] == []

    # 6) continuation_context respects quoted_spans, _ENUMERATOR, and trailing parens/quotes before abbreviation_match.
    assert _sentence_ends("xem (e.g.)") == []
    assert _sentence_ends("1. Mục một.") == [len("1. Mục một.")]
    # Build a single parent manually so the unfinished tail continues into the next paragraph.
    cont_text = 'phần dẫn chưa hết\n\nnói rằng "Câu một. Câu hai." và 1. mục nhỏ rồi dừng.'
    c_start = cont_text.index("nói rằng")
    t_head = cont_text[:c_start]
    t_tail = cont_text[c_start:]
    sh_h = {"start": 0, "end": len(t_head), "source_start": 0, "source_end": len(t_head),
            "text_sha256": hashlib.sha256(t_head.encode("utf-8")).hexdigest()}
    sh_t = {"start": 0, "end": len(t_tail), "source_start": c_start, "source_end": len(cont_text),
            "text_sha256": hashlib.sha256(t_tail.encode("utf-8")).hexdigest()}
    sh_all = {"start": 0, "end": len(cont_text), "source_start": 0, "source_end": len(cont_text),
              "text_sha256": hashlib.sha256(cont_text.encode("utf-8")).hexdigest()}
    cont_bundle = {
        "children": [
            {"id": "ch0", "source_id": "s", "section_path": [], "context_path": [], "text": t_head,
             "search_text": t_head, "parent_id": "p", "parent_start": 0, "parent_end": c_start,
             "source_spans": [sh_h], "retrieval_eligible": True, "context_eligible": False, "unit_kind": "prose"},
            {"id": "ch1", "source_id": "s", "section_path": [], "context_path": [], "text": t_tail,
             "search_text": t_tail, "parent_id": "p", "parent_start": c_start, "parent_end": len(cont_text),
             "source_spans": [sh_t], "retrieval_eligible": True, "context_eligible": False, "unit_kind": "prose"},
        ],
        "parents": [
            {"id": "p", "source_id": "s", "section_path": [], "context_path": [], "text": cont_text,
             "source_spans": [sh_all], "child_ids": ["ch0", "ch1"], "kind": "text", "unit_kind": "prose"},
        ],
    }
    base_ctx = expand_context(cont_bundle, ["ch0"], allowed_child_ids={"ch0", "ch1"}, counter=WordCounter(), mode="child")
    ext = extend_continuations(cont_bundle, base_ctx, allowed_child_ids={"ch0", "ch1"}, counter=WordCounter(), max_tokens=200)
    assert ext["continuation_extension"]["applied_count"] == 1
    # Only the full end after the quote and enumerator is valid, not "Câu một." inside quotes or "1.".
    assert ext["items"][0]["text"] == cont_text

    # 7) corpus.projection_is_current rejects empty/non-str; load_retriever raises ValueError on missing manifest keys.
    assert projection_is_current(fdir, "") is False
    assert projection_is_current(fdir, None) is False  # type: ignore[arg-type]
    m_path = fdir / "manifest.json"
    manifest = json.loads(m_path.read_text(encoding="utf-8"))
    manifest["projection_version"] = ""
    m_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert projection_is_current(fdir, "") is False
    del manifest["profile_id"]
    m_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="manifest"):
        load_retriever(fdir, encoder=FakeEncoder())

    # 8) canonical_harness splits on current[-1].get("before_held") and preserves mid-chunk held gap flags.
    w_blocks = [
        {"block_id": "b1", "page": 1, "type": "Text", "text": "Đoạn trước khoảng trống.", "before_held": True},
        {"block_id": "b2", "page": 1, "type": "Text", "text": "Đoạn sau không đánh dấu after_held."},
    ]
    assert len(_paragraph_windows(w_blocks, WordCounter(), 100)) == 2

    from idp.canonical import build_canonical

    q_page = {
        "page_id": 1,
        "page_size": [400, 300],
        "processing_status": "ok",
        "review": [],
        "blocks": [
            {"block_id": "q1", "block_type": "Text", "bbox": [10, 10, 390, 30],
             "text": "1. Tính giới hạn sau:", "source": "tesseract_fallback", "confidence": 0.95, "review_flags": []},
            {"block_id": "q1x", "block_type": "Text", "bbox": [10, 40, 390, 60],
             "text": "lim x->0", "source": "tesseract_fallback", "confidence": 0.30,
             "review_flags": [{"code": "LOW_CONFIDENCE", "severity": "warning"}]},
            {"block_id": "q1a", "block_type": "Text", "bbox": [10, 70, 390, 90],
             "text": "A. 0", "source": "tesseract_fallback", "confidence": 0.95, "review_flags": []},
        ],
    }
    q_doc = build_canonical([q_page], "f.pdf", "d" * 64, "t", expected_pages=[1])
    q_doc["question_groups"] = [
        {"id": "g1", "status": "needs_review", "source_blocks": [{"block_id": "q1"}, {"block_id": "q1x"}, {"block_id": "q1a"}]}
    ]
    q_chunks = build_chunks(q_doc)
    assert len(q_chunks) == 1
    assert q_chunks[0]["held_gap_before"] is True
    assert q_chunks[0]["held_gap_after"] is True
