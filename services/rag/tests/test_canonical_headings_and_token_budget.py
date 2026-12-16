"""Canonical-format headings, the embedding token counter and provider payload faults.

* Projected Canonical text keeps OCR/IDP body text verbatim. A PDF bullet split
  onto its own line ("…chấm điểm 0.⏎-") must not turn the line above into a
  setext heading: the sentence then left every child body (breadcrumb only).
* The HTTP encoder budgets chunks with the served model's tokenizer when one is
  configured, else with an estimate that does not undercount LaTeX.
* A provider payload fault is an EmbeddingResponseError (retryable RuntimeError),
  never a ValueError (which index builds treat as a permanent source defect).
"""
from __future__ import annotations

import math

import pytest

from rag.chunking.chunking import CHUNKING_VERSION, chunk_text
from rag.chunking.text_source import TEXT_SOURCE_VERSION, parse_text
from rag.embedding.http_embedding import (
    EmbeddingResponseError,
    HttpEmbeddingEncoder,
    _ApproximateTokenCounter,
)
from rag.indexing.canonical_text import canonical_to_markdown
from rag.indexing.rag_corpus import TextDocument, build_corpus


class _Words:
    identity = {"kind": "test_words", "unit": "tokens", "version": 1}

    def count(self, text):
        return max(1, len(text.split()))


def _kinds(text, fmt="canonical"):
    return [(b["kind"], b.get("title")) for b in parse_text(text, format=fmt)]


def test_versions_bumped_for_canonical_reader():
    assert TEXT_SOURCE_VERSION == "idp-text-source-6"
    assert CHUNKING_VERSION == "idp-text-chunking-12"


@pytest.mark.parametrize("body", [
    "Bài thi không hợp lệ sẽ được chấm điểm 0.\n-",
    "Câu 1. Điền số thích hợp vào chỗ chấm:\n-----------------------",
    "Kết quả của phép tính\n==========",
    "Số tiếp theo là\n# 5 vì quy luật cộng 1.",
    "Với mọi số thực x thỏa mãn x\n> 0 thì ta có x + 1/x ≥ 2.",
])
def test_canonical_body_lines_never_become_headings_or_quotes(body):
    text = f"## Bài 1. Ôn tập\n\n{body}\n\nĐoạn sau."
    assert _kinds(text) == [("heading", "Bài 1. Ôn tập"), ("text", None), ("text", None)]


def test_markdown_format_keeps_commonmark_headings():
    assert _kinds("Tiêu đề\n---\n\nNội dung.", fmt="markdown") == [("heading", "Tiêu đề"), ("text", None)]
    assert _kinds("Tiêu đề\n---\n\nNội dung.") == [("text", None), ("text", None)]


def test_canonical_heading_is_a_one_line_atx_paragraph():
    assert _kinds("# Chương 1\n\n## Bài 2\n\nNội dung.") == [
        ("heading", "Chương 1"), ("heading", "Bài 2"), ("text", None)]
    # An ATX line glued to body text is body text in projected input.
    assert _kinds("# Không phải tiêu đề\nvì dòng sau dính liền.") == [("text", None)]


def test_projection_headings_survive_and_false_heading_text_stays_in_body():
    artifact = {"pages": [{"page_number": 1, "blocks": [
        {"type": "SectionHeader", "text": "Quy định", "heading_level": 2},
        {"type": "Text", "text": "Bài nộp thiếu file kết quả không được chấm.\n-"},
        {"type": "Text", "text": "Bài thi gian lận sẽ được chấm điểm 0.\n-"},
        {"type": "SectionHeader", "text": "Nộp bài", "heading_level": 2},
        {"type": "Text", "text": "Nộp trước 17 giờ."},
    ]}]}
    markdown, ranges = canonical_to_markdown(artifact)
    bundle = chunk_text(markdown, counter=_Words(), source_id="doc", format="canonical", max_tokens=64)
    assert bundle["report"]["pass"], bundle["report"]["errors"]
    assert bundle["config"]["format"] == "canonical"
    assert [n["title"] for n in bundle["nodes"][1:]] == ["Quy định", "Nộp bài"]
    bodies = " ".join(c["text"] for c in bundle["children"])
    assert "Bài thi gian lận sẽ được chấm điểm 0." in bodies
    paths = {tuple(c["context_path"]) for c in bundle["children"]}
    assert paths == {("Quy định",), ("Nộp bài",)}
    # Same section the Document locator reports for these offsets.
    assert [s["title"] for r in ranges for s in r["sections"]] == ["Quy định", "Nộp bài"]


def test_build_corpus_accepts_canonical_and_rejects_unknown_formats(tmp_path):
    class Enc:
        counter = _Words()
        identity = {"adapter": "stub", "dimension": 4, "passage_prefix": ""}

        def encode(self, texts, **_k):
            import numpy as np

            v = np.ones((len(texts), 4), dtype=np.float32)
            return v / np.linalg.norm(v, axis=1, keepdims=True), {"items": len(texts)}

    manifest = build_corpus([TextDocument("d", "## A\n\nNội dung.\n-", "canonical")], tmp_path / "c", encoder=Enc())
    assert manifest["eligible_children"] == 1
    with pytest.raises(ValueError):
        build_corpus([TextDocument("d", "x", "html")], tmp_path / "e", encoder=Enc())


def test_approximate_counter_does_not_undercount_latex():
    counter = _ApproximateTokenCounter("baai/bge-m3")
    assert counter.identity["adapter"] == "http-embedding-token-counter-2"
    latex = r"\(\frac{\sqrt{2}}{2}\) | \(\sin\alpha\) | 30° | 45°"
    words = len(latex.split())
    # The old estimate (1.35/word, len/3.5) gave 15 here; BGE-M3 needs ~40.
    assert counter.count(latex) >= 35
    assert counter.count(latex) > max(math.ceil(words * 1.35), math.ceil(len(latex) / 3.5))
    assert counter.count("") == 0


def _tiny_tokenizer(path):
    tokenizers = pytest.importorskip("tokenizers")
    from tokenizers import models, pre_tokenizers

    tok = tokenizers.Tokenizer(models.WordLevel({"[UNK]": 0, "a": 1}, unk_token="[UNK]"))
    tok.pre_tokenizer = pre_tokenizers.Whitespace()
    tok.save(str(path))
    return path


def test_encoder_counts_with_configured_tokenizer_and_identity_names_it(tmp_path):
    path = _tiny_tokenizer(tmp_path / "tokenizer.json")
    enc = HttpEmbeddingEncoder(endpoint_url="http://localhost:8080/v1/embeddings", dimension=32,
                               tokenizer_path=path, transport=lambda *_: {})
    assert enc.counter.identity["kind"] == "local_huggingface_tokenizer"
    assert enc.counter.count("a a a") == 3
    assert enc.identity["token_counter"] == enc.counter.identity
    default = HttpEmbeddingEncoder(endpoint_url="http://localhost:8080/v1/embeddings", dimension=32,
                                   tokenizer_path="", transport=lambda *_: {})
    assert default.identity["token_counter"]["adapter"] == "http-embedding-token-counter-2"
    # A configured tokenizer that does not load fails construction, never falls back.
    with pytest.raises(OSError):
        HttpEmbeddingEncoder(endpoint_url="http://localhost:8080/v1/embeddings", dimension=32,
                             tokenizer_path=tmp_path / "missing.json")


@pytest.mark.parametrize("response", [
    {"data": []},
    {"data": [{"index": 0, "embedding": [0.1] * 31}]},
    {"data": [{"index": 0, "embedding": [float("nan")] * 32}]},
    {"data": [{"index": 0, "embedding": [0.0] * 32}]},
    ["not", "an", "object"],
])
def test_provider_payload_faults_are_retryable_runtime_errors(response):
    enc = HttpEmbeddingEncoder(endpoint_url="http://localhost:8080/v1/embeddings", dimension=32,
                               transport=lambda *_: response)
    with pytest.raises(EmbeddingResponseError) as info:
        enc.encode(["xin chào"], role="passage")
    assert isinstance(info.value, RuntimeError) and not isinstance(info.value, ValueError)


def test_undecodable_response_body_is_a_transport_error():
    enc = HttpEmbeddingEncoder(endpoint_url="http://localhost:8080/v1/embeddings", dimension=32,
                               max_retries=0)

    def bad_body(_payload, _timeout=None):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    enc._send_once = bad_body
    with pytest.raises(RuntimeError, match="transport error: UnicodeDecodeError"):
        enc.encode(["xin chào"], role="passage")


def test_invalid_caller_input_stays_a_value_error():
    enc = HttpEmbeddingEncoder(endpoint_url="http://localhost:8080/v1/embeddings", dimension=32,
                               transport=lambda *_: {})
    with pytest.raises(ValueError):
        enc.encode([""], role="passage")
