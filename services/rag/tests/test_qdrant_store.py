"""Tests for QdrantCorpusIndex, grouped recall, PrefetchedDenseBackend, and load_vectors=False."""

from __future__ import annotations

import json
import uuid
from typing import ClassVar

import numpy as np
import pytest
from qdrant_client import QdrantClient
from qdrant_client.http import models

from rag.indexing.embedding_store import load_generation
from rag.indexing.qdrant_store import (
    PrefetchedDenseBackend,
    QdrantCorpusIndex,
    collection_name,
)
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.retrieval.corpus import load_retriever


class _WordCounter:
    identity: ClassVar[dict] = {"adapter": "test-qdrant-counter", "unit": "tokens"}

    def count(self, text: str) -> int:
        return max(1, len(text.split()))


class _TopicEncoder:
    """Deterministic 4-dim encoder aligning documents with selectable unit axes."""

    def __init__(self):
        self.counter = _WordCounter()
        self.identity = {
            "adapter": "test-qdrant-encoder",
            "dimension": 4,
            "passage_prefix": "",
            "query_prefix": "",
        }

    def encode(self, texts, *, role="passage", cache_dir=None, cache_queries=False, batch_size=4, progress=None):
        del role, cache_dir, cache_queries, batch_size, progress
        vecs = []
        for txt in texts:
            low = txt.lower()
            if "tinytopic" in low:
                vec = [1.0, 0.0, 0.0, 0.0]
            elif "bigdoc" in low:
                vec = [0.6, 0.8, 0.0, 0.0]
            elif "axis2" in low:
                vec = [0.0, 0.0, 1.0, 0.0]
            else:
                vec = [0.0, 0.0, 0.0, 1.0]
            arr = np.asarray(vec, dtype=np.float32)
            vecs.append(arr / np.linalg.norm(arr))
        return np.stack(vecs), {"count": len(texts)}


class _SpyQdrantClient:
    """Wrap QdrantClient(':memory:') and capture payload-index and grouped search calls."""

    def __init__(self, inner: QdrantClient):
        self.inner = inner
        self.payload_index_calls: list[dict] = []
        self.grouped_calls: list[dict] = []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def create_payload_index(self, **kwargs):
        self.payload_index_calls.append(kwargs)
        return self.inner.create_payload_index(**kwargs)

    def query_points_groups(self, **kwargs):
        self.grouped_calls.append(kwargs)
        return self.inner.query_points_groups(**kwargs)


def test_qdrant_collection_index_grouped_batching_and_exact_threshold(tmp_path):
    enc = _TopicEncoder()
    gen_id = uuid.uuid4()
    spy = _SpyQdrantClient(QdrantClient(":memory:"))
    index = QdrantCorpusIndex(
        spy, max_groups=2, overfetch_factor=3, exact_threshold=10
    )

    version_ids = [str(uuid.uuid4()) for _ in range(5)]
    docs = [
        ("v0", version_ids[0], "# BigDoc\n\nbigdoc content one.\n\nbigdoc content two."),
        ("v1", version_ids[1], "# TinyTopic\n\ntinytopic focused insight."),
        ("v2", version_ids[2], "# Axis2\n\naxis2 lesson notes."),
        ("v3", version_ids[3], "# OtherA\n\nothera notes."),
        ("v4", version_ids[4], "# OtherB\n\notherb notes."),
    ]
    all_chunk_versions: dict[str, str] = {}
    corpus_dirs = {}
    for label, vid, text in docs:
        cdir = tmp_path / label
        build_corpus(
            [TextDocument(source_id=vid, text=text, format="markdown")],
            cdir,
            encoder=enc,
            max_tokens=32,
            batch_size=4,
        )
        manifest = json.loads((cdir / "manifest.json").read_text("utf-8"))
        manifest["document_version_id"] = vid
        (cdir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        info = index.upload(cdir, generation_id=gen_id)
        assert info["collection"] == collection_name(gen_id)
        rows, _, _, _ = load_generation(cdir / "embeddings")
        for row in rows:
            all_chunk_versions[row["chunk_id"]] = vid
        corpus_dirs[vid] = cdir

    assert any(
        c["field_name"] == "document_version_id"
        and c["field_schema"] == models.PayloadSchemaType.KEYWORD
        for c in spy.payload_index_calls
    )

    # Batching: 5 versions with max_groups=2 -> 3 grouped calls with limits 2, 2, 1.
    q_vec = np.asarray([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
    hits = index.search_grouped(
        generation_id=gen_id,
        query_vector=q_vec,
        document_version_ids=version_ids,
        limit=4,
    )
    assert len(spy.grouped_calls) == 3
    assert [c["limit"] for c in spy.grouped_calls] == [2, 2, 1]
    assert all(c["group_size"] == 12 for c in spy.grouped_calls)  # 4 * 3
    assert all(
        c["search_params"] == models.SearchParams(exact=True)
        for c in spy.grouped_calls
    )
    hit_versions = {all_chunk_versions[cid] for cid, _ in hits}
    assert version_ids[1] in hit_versions
    assert all(cid in all_chunk_versions for cid, _ in hits)

    # When exact_threshold is low (<= point count), search_params becomes None (ANN mode).
    spy.grouped_calls.clear()
    index.search_grouped(
        generation_id=gen_id,
        query_vector=q_vec,
        document_version_ids=version_ids[:2],
        limit=2,
        exact_threshold=1,
    )
    assert len(spy.grouped_calls) == 1
    assert spy.grouped_calls[0]["search_params"] is None

    # Authorization scope: requesting only [v2] must never leak v0/v1 chunks.
    scoped_hits = index.search_grouped(
        generation_id=gen_id,
        query_vector=q_vec,
        document_version_ids=[version_ids[2]],
        limit=4,
    )
    assert scoped_hits
    assert {all_chunk_versions[cid] for cid, _ in scoped_hits} == {version_ids[2]}

    # Backend + PrefetchedDenseBackend respect document_version_ids filtering & cache fallback.
    backend = index.backend(generation_id=gen_id, encoder_profile_id="prof-1")
    prefetched = PrefetchedDenseBackend(
        None,
        generation_id=gen_id,
        encoder_profile_id="prof-1",
        chunk_to_version=all_chunk_versions,
        fallback=backend,
    )
    pre_hits = prefetched.search(
        q_vec, document_version_ids=[version_ids[1]], limit=3
    )
    assert {all_chunk_versions[cid] for cid, _ in pre_hits} == {version_ids[1]}
    calls_before = len(spy.grouped_calls)
    pre_hits_again = prefetched.search(
        q_vec, document_version_ids=[version_ids[1]], limit=2
    )
    assert len(spy.grouped_calls) == calls_before
    assert len(pre_hits_again) <= 2

    # delete_version & delete_collection
    deleted_count = index.delete_version(
        generation_id=gen_id, document_version_id=version_ids[4]
    )
    assert deleted_count >= 1
    assert index.delete_collection(generation_id=gen_id) is True
    assert index.delete_collection(generation_id=gen_id) is False


def test_load_generation_without_vectors_validates_integrity(tmp_path):
    enc = _TopicEncoder()
    cdir = tmp_path / "corpus"
    build_corpus(
        [TextDocument(source_id="doc-lv", text="# H\n\nhello world", format="markdown")],
        cdir,
        encoder=enc,
        max_tokens=32,
        batch_size=4,
    )
    emb_dir = cdir / "embeddings"
    rows, vectors, profile, manifest = load_generation(emb_dir, load_vectors=False)
    assert vectors is None
    assert len(rows) == manifest["rows"]
    assert profile["dimension"] == 4

    # Regular retriever load still works normally.
    retriever, _, _ = load_retriever(cdir, encoder=enc)
    assert len(retriever.row_ids) == len(rows)

    # Tampered vectors.npy fails checksum even when load_vectors=False.
    vec_file = emb_dir / "vectors.npy"
    vec_file.write_bytes(b"corrupted" + vec_file.read_bytes()[9:])
    with pytest.raises(ValueError, match="checksum mismatch"):
        load_generation(emb_dir, load_vectors=False)


def _build_version_corpus(cdir, vid: str, text: str, enc) -> None:
    build_corpus(
        [TextDocument(source_id=vid, text=text, format="markdown")],
        cdir,
        encoder=enc,
        max_tokens=32,
        batch_size=4,
    )
    manifest = json.loads((cdir / "manifest.json").read_text("utf-8"))
    manifest["document_version_id"] = vid
    (cdir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_reupload_same_version_with_new_content_replaces_points(tmp_path):
    """Approving a held block re-publishes the version with new chunk ids."""
    enc = _TopicEncoder()
    gen_id = uuid.uuid4()
    index = QdrantCorpusIndex(QdrantClient(":memory:"))
    vid, other = str(uuid.uuid4()), str(uuid.uuid4())

    _build_version_corpus(tmp_path / "other", other, "# OtherA\n\nothera notes.", enc)
    index.upload(tmp_path / "other", generation_id=gen_id)
    _build_version_corpus(
        tmp_path / "v1", vid, "# BigDoc\n\nbigdoc one.\n\nbigdoc two.\n\nbigdoc three.", enc
    )
    first = index.upload(tmp_path / "v1", generation_id=gen_id)

    _build_version_corpus(
        tmp_path / "v2", vid, "# TinyTopic\n\ntinytopic approved block.", enc
    )
    second = index.upload(tmp_path / "v2", generation_id=gen_id)
    rows, _, _, _ = load_generation(tmp_path / "v2" / "embeddings")
    assert second["points"] == len(rows)
    assert second["points"] != first["points"] or first["points"] == len(rows)

    hits = index.search_grouped(
        generation_id=gen_id,
        query_vector=np.asarray([0.6, 0.8, 0.0, 0.0], dtype=np.float32),
        document_version_ids=[vid],
        limit=10,
    )
    assert {cid for cid, _ in hits} <= {row["chunk_id"] for row in rows}
    # The other version's points are untouched.
    other_rows, _, _, _ = load_generation(tmp_path / "other" / "embeddings")
    other_hits = index.search_grouped(
        generation_id=gen_id,
        query_vector=np.asarray([0.0, 0.0, 0.0, 1.0], dtype=np.float32),
        document_version_ids=[other],
        limit=10,
    )
    assert {cid for cid, _ in other_hits} == {row["chunk_id"] for row in other_rows}


def test_vector_contract_mismatch_is_retriable_store_error(tmp_path):
    from rag.indexing.qdrant_store import QdrantStoreError

    enc = _TopicEncoder()
    gen_id = uuid.uuid4()
    client = QdrantClient(":memory:")
    client.create_collection(
        collection_name=collection_name(gen_id),
        vectors_config=models.VectorParams(size=8, distance=models.Distance.COSINE),
    )
    index = QdrantCorpusIndex(client)
    vid = str(uuid.uuid4())
    _build_version_corpus(tmp_path / "v", vid, "# H\n\nhello world", enc)
    with pytest.raises(QdrantStoreError):
        index.upload(tmp_path / "v", generation_id=gen_id)
    assert not issubclass(QdrantStoreError, ValueError)


def test_per_version_search_keeps_each_documents_top_hits(tmp_path):
    """One strong document must not crowd a weaker one out of dense recall."""
    enc = _TopicEncoder()
    gen_id = uuid.uuid4()
    index = QdrantCorpusIndex(QdrantClient(":memory:"))
    strong, weak = str(uuid.uuid4()), str(uuid.uuid4())
    _build_version_corpus(
        tmp_path / "s",
        strong,
        "# TinyTopic\n\n" + "\n\n".join(f"tinytopic fact {i}." for i in range(6)),
        enc,
    )
    _build_version_corpus(tmp_path / "w", weak, "# Axis2\n\naxis2 notes.", enc)
    index.upload(tmp_path / "s", generation_id=gen_id)
    index.upload(tmp_path / "w", generation_id=gen_id)
    weak_rows, _, _, _ = load_generation(tmp_path / "w" / "embeddings")
    weak_ids = {row["chunk_id"] for row in weak_rows}
    query = np.asarray([1.0, 0.0, 0.0, 0.0], dtype=np.float32)

    combined = index.search_grouped(
        generation_id=gen_id, query_vector=query, document_version_ids=[strong, weak], limit=1
    )
    per_version = index.search_grouped(
        generation_id=gen_id,
        query_vector=query,
        document_version_ids=[strong, weak],
        limit=1,
        per_version=True,
    )
    assert not weak_ids & {cid for cid, _ in combined}
    assert weak_ids & {cid for cid, _ in per_version}
    assert len(per_version) == 2
