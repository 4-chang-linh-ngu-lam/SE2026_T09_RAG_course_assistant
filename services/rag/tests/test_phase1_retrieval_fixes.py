"""Phase 1 regression tests for retrieval, embedding, rerank fallback, and citation budgets."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SERVICES_ROOT = Path(__file__).resolve().parents[2]
if str(SERVICES_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICES_ROOT))

from rag.citations.source_quotes import (
    MAX_SENTENCE_UNITS,
    SourceBoundSchemaError,
    sentence_unit_enums,
    source_quote_enums,
)
from rag.embedding.bge_embedding import (
    CANARY_TEXTS,
    OnnxBgeM3,
    canary_vectors_compatible,
    compatible_encoder_identity,
    compute_canary_vector,
    compute_canary_vectors,
    encoder_identities_compatible,
)
from rag.generation.contracts.citations import sentence_id_index
from rag.indexing.embedding_store import compatibility_profile_id
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.retrieval.corpus import corpus_is_compatible, load_retriever
from rag.retrieval.retrieval import RetrievalConfig
from rag.search.retrieval_plan import SearchRequest, make_plan
from rag.search.text_reranking import PairBudgetError


class _WordCounter:
    def __init__(self, *, unit: str = "tokens") -> None:
        self.identity = {"kind": "test-word", "unit": unit, "version": 1}

    def count(self, text: str) -> int:
        return len(text.split())


class _CompatibleFakeEncoder:
    def __init__(self, *, threads: int = 2, max_tokens: int = 512, canary: list[float] | None = None, sha: str = "a" * 64) -> None:
        self.counter = _WordCounter()
        self.identity = {
            "adapter": "idp-bge-m3-onnx-dense-1",
            "model": "BAAI/bge-m3",
            "model_sha256": sha,
            "tokenizer_sha256": "b" * 64,
            "dimension": 4,
            "pooling": "cls_l2",
            "max_input_tokens": max_tokens,
            "query_prefix": "",
            "passage_prefix": "",
            "intra_threads": threads,
            "inter_threads": 1,
            "providers": ["CPUExecutionProvider"],
            "onnxruntime": "1.20.0",
            "tokenizers": "0.21.0",
            "cpu_mem_arena": False,
            "memory_pattern": False,
        }
        self._canary = canary

    def canary_vector(self) -> list[float]:
        return list(self._canary) if self._canary is not None else [1.0, 0.0, 0.0, 0.0]

    def encode(self, texts, *, role, cache_dir=None, cache_queries=False, batch_size=4, progress=None):
        del cache_dir, cache_queries, progress
        import numpy as np

        truncated = 0
        out = []
        max_tokens = self.identity["max_input_tokens"]
        for text in texts:
            toks = text.split()
            if len(toks) > max_tokens:
                if role != "query":
                    raise ValueError(f"exceeds {max_tokens} tokens")
                toks = toks[:max_tokens]
                truncated += 1
            val = float((len(" ".join(toks)) % 7) + 1)
            vec = np.array([val, 1.0, 0.5, 0.25], dtype=np.float32)
            vec = vec / np.linalg.norm(vec)
            out.append(vec)
        return np.stack(out), {
            "seconds": 0.0,
            "items": len(texts),
            "cache_hits": 0,
            "input_tokens": sum(len(t.split()) for t in texts),
            "max_input_tokens_observed": max_tokens,
            "batch_size": batch_size,
            "truncated_queries": truncated,
        }


def test_make_plan_skips_duplicate_and_substring_context_hint():
    p_eq = make_plan(SearchRequest("Phương trình vi phân", context_hint="phương trình vi phân"))
    assert p_eq["queries"] == ["Phương trình vi phân"]

    p_sub = make_plan(SearchRequest("Giải thích định lý Pi-ta-go", context_hint="định lý Pi-ta-go"))
    assert p_sub["queries"] == ["Giải thích định lý Pi-ta-go"]

    p_distinct = make_plan(SearchRequest("Nó bằng gì?", context_hint="Hệ thức Vi-ét"))
    assert p_distinct["queries"] == ["Hệ thức Vi-ét\nNó bằng gì?"]


def test_bge_encode_truncates_queries_safely_and_keeps_passage_strict():
    import numpy as np

    enc = OnnxBgeM3.__new__(OnnxBgeM3)
    enc.np = np
    enc.max_tokens = 8
    enc.pad = 0
    enc.eos = 2
    enc._canary_vector = None
    enc.input_names = {"input_ids", "attention_mask"}
    enc.identity = {
        "adapter": "idp-bge-m3-onnx-dense-1",
        "model": "BAAI/bge-m3",
        "max_input_tokens": 8,
        "intra_threads": 2,
    }
    captured_ids: list[list[int]] = []

    class _FakeTok:
        def encode(self, text, add_special_tokens=True):
            del add_special_tokens
            toks = list(range(10, 10 + len(text.split())))
            return SimpleNamespace(ids=[1, *toks, 2])

    class _FakeSession:
        def run(self, _names, feed):
            arr = feed["input_ids"]
            captured_ids.append(arr[0].tolist())
            hidden = np.ones((arr.shape[0], arr.shape[1], 1024), dtype=np.float32)
            return [hidden]

    enc.tokenizer = _FakeTok()
    enc.session = _FakeSession()

    long_text = " ".join(f"w{i}" for i in range(15))
    vecs, stats = enc.encode([long_text], role="query", batch_size=1)
    assert vecs.shape == (1, 1024)
    assert stats["truncated_queries"] == 1
    assert len(captured_ids[0]) == 8
    assert captured_ids[0][-1] == 2  # closing EOS preserved

    with pytest.raises(ValueError, match="truncation is forbidden"):
        enc.encode([long_text], role="passage", batch_size=1)


def test_retriever_drops_context_hint_before_overflow_and_traces_it(tmp_path):
    enc = _CompatibleFakeEncoder(max_tokens=10)
    doc = TextDocument(
        source_id="src-1",
        text="Phương trình bậc hai có biệt thức delta bằng b bình trừ 4ac. Hệ thức Vi-ét nêu tổng và tích nghiệm.",
    )
    corpus_dir = tmp_path / "corpus"
    build_corpus([doc], corpus_dir, encoder=enc, max_tokens=10)
    retriever, _, _ = load_retriever(
        corpus_dir,
        encoder=enc,
        config=RetrievalConfig(arms=("dense", "lexical"), decompose_comparisons=False),
    )

    resp = retriever.retrieve(
        SearchRequest(
            "biệt thức delta",
            context_hint="Đây là một đoạn gợi ý ngữ cảnh rất dài chứa hơn mười từ khác nhau trong câu",
        ),
        authorize=lambda: set(retriever.children),
    )
    assert resp["context"]["items"]
    assert resp["trace"]["query_context_hint_dropped"] >= 1


def test_reranker_partial_fallback_on_pair_budget_error(tmp_path):
    enc = _CompatibleFakeEncoder(max_tokens=128)
    texts = [
        "Định luật thứ nhất Newton phát biểu về quán tính của vật chuyển động.",
        "Định luật thứ hai Newton liên hệ lực và gia tốc trong chuyển động cơ học.",
        ("Đoạn văn rất dài về chuyển động lực học " + "chi tiết mở rộng " * 14).strip(),
        "Định luật thứ ba Newton nói về lực và phản lực giữa hai vật tương tác.",
    ]
    docs = [TextDocument(source_id=f"s{i}", text=t) for i, t in enumerate(texts, 1)]
    corpus_dir = tmp_path / "corpus_rerank"
    build_corpus(docs, corpus_dir, encoder=enc, max_tokens=128)

    class _SelectiveReranker:
        def __init__(self) -> None:
            self.identity = {"adapter": "test-rerank", "max_pair_tokens": 25}

        def score(self, query, cands, *, batch_size=8):
            del query, batch_size
            import numpy as np

            if any(len(c) > 120 for c in cands):
                raise PairBudgetError("pair_over_budget")
            out = np.array([float(len(c)) * 0.01 for c in cands], dtype=np.float32)
            return out, {"items": len(cands), "max_pair_tokens_observed": 20}

    reranker = _SelectiveReranker()
    retriever, _, _ = load_retriever(
        corpus_dir,
        encoder=enc,
        reranker=reranker,
        config=RetrievalConfig(arms=("dense", "lexical"), rerank_limit=4, seed_limit=4, decompose_comparisons=False),
    )
    resp = retriever.retrieve(
        SearchRequest("Định luật Newton"),
        authorize=lambda: set(retriever.children),
    )
    rr_trace = resp["trace"]["passes"][-1]["rerank"]
    assert rr_trace["status"] == "applied_partial"
    assert rr_trace["skipped_budget"] == 1
    assert "rerank_partial_fallback" in resp["flags"]


def test_encoder_identity_compatibility_and_canary_validation(tmp_path):
    enc2 = _CompatibleFakeEncoder(threads=2, canary=[1.0, 0.0, 0.0, 0.0])
    enc8 = _CompatibleFakeEncoder(threads=8, canary=[1.0, 0.0, 0.0, 0.0])
    enc8.identity["providers"] = ["CPUExecutionProvider", "CustomProvider"]
    enc8.identity["cpu_mem_arena"] = True

    doc = TextDocument(source_id="src-compat", text="Hàm số bậc nhất có dạng y = ax + b với a khác 0.")
    corpus_dir = tmp_path / "corpus_compat"
    build_corpus([doc], corpus_dir, encoder=enc2, max_tokens=128)

    assert encoder_identities_compatible(enc2.identity, enc8.identity)
    assert compatible_encoder_identity(enc2.identity) == compatible_encoder_identity(enc8.identity)
    assert compatibility_profile_id({"dimension": 4, "encoder": enc2.identity, "input_view": "v1", "canary_vector": [1.0]}) == compatibility_profile_id({"dimension": 4, "encoder": enc8.identity, "input_view": "v1"})
    assert corpus_is_compatible(corpus_dir, encoder=enc8)

    # Sidecar canary.json stored cleanly without polluting profile.json.
    canary_sidecar = corpus_dir / "embeddings" / "canary.json"
    assert canary_sidecar.exists()
    profile_data = json.loads((corpus_dir / "embeddings" / "profile.json").read_text("utf-8"))
    assert "canary_vector" not in profile_data

    # Changing onnxruntime or tokenizers breaks compatibility.
    enc_ort = _CompatibleFakeEncoder(threads=8, canary=[1.0, 0.0, 0.0, 0.0])
    enc_ort.identity["onnxruntime"] = "1.99.0"
    assert not encoder_identities_compatible(enc2.identity, enc_ort.identity)
    assert not corpus_is_compatible(corpus_dir, encoder=enc_ort)

    enc_tok = _CompatibleFakeEncoder(threads=8, canary=[1.0, 0.0, 0.0, 0.0])
    enc_tok.identity["tokenizers"] = "0.99.0"
    assert not encoder_identities_compatible(enc2.identity, enc_tok.identity)
    assert not corpus_is_compatible(corpus_dir, encoder=enc_tok)

    retriever, _, _ = load_retriever(corpus_dir, encoder=enc8)
    assert retriever.identity["compatibility_profile_id"]

    # Mutated runtime-only key after binding remains valid, while changed model_sha256 fails.
    enc8.identity["intra_threads"] = 16
    assert retriever.retrieve(SearchRequest("y = ax + b"), authorize=lambda: set(retriever.children))
    enc_wrong_sha = _CompatibleFakeEncoder(threads=8, canary=[1.0, 0.0, 0.0, 0.0], sha="c" * 64)
    assert not corpus_is_compatible(corpus_dir, encoder=enc_wrong_sha)

    # Drifted canary vector (< 0.999 cosine) is rejected at both corpus check and load_retriever.
    enc_drifted = _CompatibleFakeEncoder(threads=8, canary=[0.0, 1.0, 0.0, 0.0])
    assert not corpus_is_compatible(corpus_dir, encoder=enc_drifted)
    with pytest.raises(ValueError, match="canary"):
        load_retriever(corpus_dir, encoder=enc_drifted)

    # 3-domain CANARY_TEXTS checks + legacy single-canary backward compatibility.
    assert len(CANARY_TEXTS) == 3
    v3_a = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0]]
    v3_drift = [[1.0, 0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 1.0], [0.0, 0.0, 1.0, 0.0]]
    assert canary_vectors_compatible(v3_a, v3_a)
    assert not canary_vectors_compatible(v3_a, v3_drift)
    assert canary_vectors_compatible([1.0, 0.0, 0.0, 0.0], v3_a)
    assert not canary_vectors_compatible([0.0, 1.0, 0.0, 0.0], v3_a)

    # Legacy missing canary remains compatible.
    assert canary_vectors_compatible(None, compute_canary_vectors(enc_drifted))
    assert canary_vectors_compatible(None, compute_canary_vector(enc_drifted))
    assert not canary_vectors_compatible([1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0])


def test_reranker_pair_budget_fallback_single_query_and_deadline_cutoff(tmp_path):
    enc = _CompatibleFakeEncoder(max_tokens=128)
    texts = [
        "Định luật thứ nhất Newton phát biểu về quán tính của vật chuyển động.",
        ("Đoạn văn rất dài về chuyển động lực học " + "chi tiết mở rộng " * 14).strip(),
        "Định luật thứ hai Newton liên hệ lực và gia tốc trong chuyển động cơ học.",
        "Định luật thứ ba Newton nói về lực và phản lực giữa hai vật tương tác.",
    ]
    docs = [TextDocument(source_id=f"s{i}", text=t) for i, t in enumerate(texts, 1)]
    corpus_dir = tmp_path / "corpus_rerank_single_q"
    build_corpus(docs, corpus_dir, encoder=enc, max_tokens=128)

    class _SingleQueryRecorderReranker:
        def __init__(self, *, slow_until_deadline: bool = False) -> None:
            self.identity = {"adapter": "test-rerank", "max_pair_tokens": 25}
            self.single_queries: list[str] = []
            self.slow_until_deadline = slow_until_deadline

        def score(self, query, cands, *, batch_size=8):
            del batch_size
            import time as _time

            import numpy as np

            if len(cands) > 1 or any(len(c) > 120 for c in cands):
                raise PairBudgetError("pair_over_budget")
            self.single_queries.append(query)
            if self.slow_until_deadline:
                _time.sleep(0.08)
            return np.array([1.0], dtype=np.float32), {"items": 1, "max_pair_tokens_observed": 20}

    reranker = _SingleQueryRecorderReranker()
    retriever, _, _ = load_retriever(
        corpus_dir,
        encoder=enc,
        reranker=reranker,
        config=RetrievalConfig(arms=("dense", "lexical"), rerank_limit=4, seed_limit=4, decompose_comparisons=False),
    )
    resp = retriever.retrieve(
        SearchRequest("Định luật Newton", context_hint="Cơ học cổ điển"),
        authorize=lambda: set(retriever.children),
    )
    rr_trace = resp["trace"]["passes"][-1]["rerank"]
    assert rr_trace["status"] == "applied_partial"
    assert rr_trace["used_raw_query"] is True
    # Every candidate in fallback loop is scored against the exact same raw_query (zero scale mixing).
    assert reranker.single_queries
    assert set(reranker.single_queries) == {"Định luật Newton"}

    # If soft deadline expires before 2 candidates finish in single-candidate loop, stop cleanly.
    slow_reranker = _SingleQueryRecorderReranker(slow_until_deadline=True)
    slow_ret, _, _ = load_retriever(
        corpus_dir,
        encoder=enc,
        reranker=slow_reranker,
        config=RetrievalConfig(
            arms=("dense", "lexical"),
            rerank_limit=4,
            seed_limit=4,
            decompose_comparisons=False,
            soft_deadline_ms=60,
        ),
    )
    slow_resp = slow_ret.retrieve(
        SearchRequest("Định luật Newton", context_hint="Cơ học cổ điển"),
        authorize=lambda: set(slow_ret.children),
    )
    assert slow_resp["trace"]["passes"][-1]["rerank"]["status"] == "skipped_soft_deadline"


def test_sentence_unit_enums_isolates_budget_from_subclause_explosion():
    # Construct 14 records with long (>160 chars) multi-clause sentences (>256 total snippets, ~56 sentence units).
    clauses = ", ".join(f"thành phần thứ {i}" for i in range(1, 16))
    text = f"Chuỗi phân tích thứ nhất gồm {clauses}. Chuỗi phân tích thứ hai gồm {clauses}."
    evidence = [
        {
            "id": f"S{idx}",
            "title": f"Mục {idx}",
            "text": text,
            "record": {"source_id": f"src-{idx}", "section_path": ["A"], "text": text},
        }
        for idx in range(1, 15)
    ]
    with pytest.raises(SourceBoundSchemaError, match="snippet_budget_exceeded"):
        source_quote_enums(evidence)

    units = sentence_unit_enums(evidence)
    total_units = sum(len(v) for v in units.values())
    assert 0 < total_units <= MAX_SENTENCE_UNITS
    prompt_items, id_map = sentence_id_index(evidence)
    assert len(prompt_items) == 14
    assert len(id_map) == total_units


def test_missing_canary_short_circuits_forward_pass_and_copy_bundles_control(tmp_path):
    class _NoCanaryBuildEncoder(_CompatibleFakeEncoder):
        def canary_vectors(self):
            return None

        def canary_vector(self):
            return None

    class _SpyEncoder(_CompatibleFakeEncoder):
        def canary_vectors(self):
            raise AssertionError("compute_canary_vectors must not run when stored_canaries is None")

        def canary_vector(self):
            raise AssertionError("compute_canary_vector must not run when stored_canaries is None")

    enc_build = _NoCanaryBuildEncoder(threads=2)
    doc = TextDocument(source_id="src-no-canary", text="Định luật Bảo toàn năng lượng phát biểu về tổng năng lượng không đổi.")
    corpus_dir = tmp_path / "corpus_no_canary"
    build_corpus([doc], corpus_dir, encoder=enc_build, max_tokens=128)
    assert not (corpus_dir / "embeddings" / "canary.json").exists()

    spy = _SpyEncoder(threads=4)
    assert corpus_is_compatible(corpus_dir, encoder=spy)
    retriever, _, _ = load_retriever(corpus_dir, encoder=spy)
    assert retriever._lexical_index.cache_info().maxsize == 2
    resp = retriever.retrieve(
        SearchRequest("Bảo toàn năng lượng"),
        authorize=lambda: set(retriever.children),
    )
    assert resp["context"]["items"]

    # Direct TextRetriever still isolates caller-mutated bundles by default (_copy_bundles=True).
    bundles_copy = json.loads((corpus_dir / "bundles.json").read_bytes())
    ret_isolated = type(retriever)(
        bundles_copy,
        sources={doc.source_id: doc.text},
        generation_dir=corpus_dir / "embeddings",
        encoder=spy,
        chunk_counter=spy.counter,
    )
    first_child_id = bundles_copy[0]["children"][0]["id"]
    bundles_copy[0]["children"][0]["text"] = "mutated outside"
    assert ret_isolated.children[first_child_id]["text"] != "mutated outside"


def test_onnx_bge_m3_shares_single_tokenizer_with_local_counter(tmp_path, monkeypatch):
    import onnxruntime as ort
    from tokenizers import Tokenizer, models, pre_tokenizers

    tok = Tokenizer(models.WordLevel({"<unk>": 0, "<pad>": 1, "</s>": 2, "hình": 3, "học": 4}, unk_token="<unk>"))
    tok.pre_tokenizer = pre_tokenizers.Whitespace()
    tok_path = tmp_path / "tokenizer.json"
    tok.save(str(tok_path))
    model_path = tmp_path / "model.onnx"
    model_path.write_bytes(b"fake-onnx")

    class _FakeSession:
        def __init__(self, *_a, **_kw):
            pass

        def get_providers(self):
            return ["CPUExecutionProvider"]

        def get_inputs(self):
            return [SimpleNamespace(name="input_ids"), SimpleNamespace(name="attention_mask")]

    monkeypatch.setattr(ort, "InferenceSession", _FakeSession)
    enc = OnnxBgeM3(
        model_path,
        tok_path,
        provenance={"repo": "BAAI/bge-m3", "revision": "r1", "variant": "onnx"},
    )
    assert enc.tokenizer is enc.counter._tokenizer
    assert enc.counter.count("hình học") >= 2
