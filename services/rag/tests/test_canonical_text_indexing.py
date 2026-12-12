"""Tests for Canonical-to-Markdown projection, span location, and corpus roundtrip."""

import hashlib
import re
from typing import ClassVar

import numpy as np
from rag.chunking.chunking import chunk_text
from rag.indexing import canonical_to_markdown, locate_spans_in_canonical
from rag.indexing.canonical_text import canonical_tutor_coverage
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.retrieval.corpus import corpus_is_compatible, load_retriever
from rag.search.retrieval_plan import SearchRequest


class _WordCounter:
    identity: ClassVar = {"kind": "fixture_words", "unit": "tokens", "version": 1}

    def count(self, text: str) -> int:
        return len(re.findall(r"\w+|[^\w\s]", text)) + 2


class _FakeEncoder:
    counter = _WordCounter()
    identity: ClassVar = {
        "adapter": "fixture-bow",
        "dimension": 32,
        "passage_prefix": "",
    }

    def encode(self, texts, **_kwargs):
        vectors = np.zeros((len(texts), 32), dtype=np.float32)
        vectors[:, 0] = 1e-3
        for index, text in enumerate(texts):
            for word in re.findall(r"\w+", text.casefold()):
                column = hashlib.sha256(word.encode()).digest()[0] % 32
                vectors[index, column] += 1
        vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
        return vectors, {"items": len(texts)}


def _sample_canonical() -> dict:
    return {
        "schema_version": "idp-canonical-1",
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"type": "PageHeader", "text": "Sách giáo khoa Toán 10"},
                    {"type": "SectionHeader", "text": "Chương 1. Mệnh đề và tập hợp"},
                    {"type": "Text", "text": "Mệnh đề là một câu khẳng định đúng hoặc sai."},
                    {"type": "Text", "text": "Nội dung bị giữ rà soát", "held": True},
                    {"type": "PageNumber", "text": "1"},
                ],
            },
            {
                "page_number": 2,
                "blocks": [
                    {"type": "Picture", "text": "", "markdown": "![](assets/fig1.png)"},
                    {"type": "Text", "text": "Nội dung bị loại bỏ", "excluded": True},
                    {"type": "SectionHeader", "text": "## Bài 2. Tập hợp"},
                    {
                        "type": "Text",
                        "text": "Tập hợp gồm các phần tử xác định với công thức $x^2 + 1 \\ge 1$.",
                    },
                ],
            },
        ],
    }


def test_canonical_to_markdown_filters_blocks_and_tracks_exact_offsets():
    canonical = _sample_canonical()
    text, page_ranges = canonical_to_markdown(canonical)

    assert "Sách giáo khoa Toán 10" not in text
    assert "Nội dung bị giữ rà soát" not in text
    assert "Nội dung bị loại bỏ" not in text
    assert "fig1.png" not in text
    assert "## Chương 1. Mệnh đề và tập hợp" in text
    assert "## Bài 2. Tập hợp" in text
    assert len(page_ranges) == 2

    for page_info in page_ranges:
        page_slice = text[page_info["start"] : page_info["end"]]
        assert page_slice
        for sec in page_info["sections"]:
            assert sec["title"] in text[sec["start"] : sec["end"]]

    p2_pos = text.index("phần tử xác định")
    assert locate_spans_in_canonical(canonical, [(p2_pos, p2_pos + 10)], file_type="PDF") == {
        "page": 2,
        "section": "Bài 2. Tập hợp",
    }
    assert locate_spans_in_canonical(canonical, [(p2_pos, p2_pos + 10)], file_type="PPTX") == {
        "slide": 2,
        "section": "Bài 2. Tập hợp",
    }


def test_canonical_markdown_roundtrip_with_build_corpus_and_locate(tmp_path):
    canonical = _sample_canonical()
    text, _ = canonical_to_markdown(canonical)

    bundle = chunk_text(text, source_id="doc-v1", counter=_WordCounter(), max_tokens=128)
    assert bundle["report"]["pass"]

    corpus_dir = tmp_path / "corpus"
    build_corpus(
        [TextDocument(source_id="doc-v1", text=text, format="markdown")],
        corpus_dir,
        encoder=_FakeEncoder(),
        max_tokens=128,
    )
    retriever, _, _ = load_retriever(corpus_dir, encoder=_FakeEncoder())
    allowed = set(retriever.children)
    result = retriever.retrieve(
        SearchRequest("Tập hợp gồm các phần tử công thức x^2"),
        authorize=lambda: allowed,
    )
    items = result["context"]["items"]
    assert items
    top = items[0]
    spans = [(s["source_start"], s["source_end"]) for s in top["source_spans"]]
    located = locate_spans_in_canonical(canonical, spans, file_type="PDF")
    assert located == {"page": 2, "section": "Bài 2. Tập hợp"}


def test_onnx_bge_m3_validates_and_records_arena_options(tmp_path, monkeypatch):
    import sys
    import types
    import pytest
    from rag.embedding.bge_embedding import OnnxBgeM3

    model_path = tmp_path / "model.onnx"
    tok_path = tmp_path / "tokenizer.json"
    model_path.write_bytes(b"fake-onnx")
    tok_path.write_text('{"version":"1.0"}', encoding="utf-8")

    captured = {}

    class _FakeOptions:
        def __init__(self):
            self.intra_op_num_threads = 0
            self.inter_op_num_threads = 0
            self.enable_cpu_mem_arena = False
            self.enable_mem_pattern = False

    class _FakeSession:
        def __init__(self, _path, sess_options=None, providers=None):
            captured["arena"] = sess_options.enable_cpu_mem_arena
            captured["pattern"] = sess_options.enable_mem_pattern
            captured["threads"] = sess_options.intra_op_num_threads
            captured["providers"] = list(providers or [])

        def get_providers(self):
            return ["CPUExecutionProvider"]

        def get_inputs(self):
            return [types.SimpleNamespace(name="input_ids"), types.SimpleNamespace(name="attention_mask")]

    fake_ort = types.SimpleNamespace(
        __version__="1.0-fake",
        SessionOptions=_FakeOptions,
        InferenceSession=_FakeSession,
    )

    class _FakeTok:
        def no_truncation(self):
            pass

        def no_padding(self):
            pass

        def token_to_id(self, tok):
            return 1 if tok == "<pad>" else None

    fake_tok_mod = types.SimpleNamespace(
        __version__="0.1-fake",
        Tokenizer=types.SimpleNamespace(
            from_file=lambda _p: _FakeTok(),
            from_str=lambda _s: _FakeTok(),
        ),
    )
    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)
    monkeypatch.setitem(sys.modules, "tokenizers", fake_tok_mod)

    prov = {"repo": "BAAI/bge-m3", "revision": "rev1", "variant": "onnx"}
    with pytest.raises(ValueError, match="booleans"):
        OnnxBgeM3(model_path, tok_path, provenance=prov, cpu_mem_arena=1)  # type: ignore[arg-type]

    enc = OnnxBgeM3(
        model_path,
        tok_path,
        provenance=prov,
        threads=8,
        cpu_mem_arena=True,
        memory_pattern=True,
    )
    assert captured == {"arena": True, "pattern": True, "threads": 8, "providers": ["CPUExecutionProvider"]}
    assert enc.identity["cpu_mem_arena"] is True
    assert enc.identity["memory_pattern"] is True
    assert enc.identity["intra_threads"] == 8


def test_corpus_is_compatible_checks_chunking_and_encoder(tmp_path):
    canonical = _sample_canonical()
    text, _ = canonical_to_markdown(canonical)
    corpus_dir = tmp_path / "compat_corpus"
    enc_a = _FakeEncoder()
    build_corpus(
        [TextDocument(source_id="doc-v1", text=text, format="markdown")],
        corpus_dir,
        encoder=enc_a,
        max_tokens=128,
    )

    class _OtherEncoder(_FakeEncoder):
        identity: ClassVar = {
            "adapter": "other-encoder",
            "dimension": 32,
            "passage_prefix": "",
        }

    assert corpus_is_compatible(corpus_dir, encoder=enc_a) is True
    assert corpus_is_compatible(corpus_dir, encoder=_OtherEncoder()) is False


def test_canonical_tutor_coverage_and_review_approved_blocks():
    held_only = {
        "schema_version": "idp-canonical-1",
        "pages": [
            {
                "page_number": 1,
                "blocks": [
                    {"block_id": "b-eq", "type": "Equation", "text": "x^2 = 4", "held": True, "hold_reasons": ["LOW_CONFIDENCE"]},
                    {"block_id": "b-tbl", "type": "Table", "text": "| A | B |", "held": True, "hold_reasons": ["TABLE_STRUCTURE_REVIEW"]},
                ],
            }
        ],
    }
    cov = canonical_tutor_coverage(held_only)
    assert cov["total_blocks"] == 2
    assert cov["usable_blocks"] == 0
    assert cov["held_blocks"] == 2
    assert cov["usable_ratio"] == 0.0
    assert cov["held_block_types"] == {"Equation": 1, "Table": 1}
    # ISS-06: held content leaves a non-quotable marker instead of vanishing.
    assert canonical_to_markdown(held_only)[0] == "⟦Phần tài liệu chưa dùng được: công thức, bảng⟧"

    held_only["pages"][0]["blocks"][0]["review_approved"] = True
    cov_after = canonical_tutor_coverage(held_only)
    assert cov_after["usable_blocks"] == 1
    assert cov_after["held_blocks"] == 1
    assert cov_after["review_approved_blocks"] == 1
    assert "x^2 = 4" in canonical_to_markdown(held_only)[0]

