from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import ClassVar

import numpy as np
import pytest
from test_storage_and_secrets import FakeS3

from rag.indexing.artifact_store import S3CorpusStore
from rag.indexing.rag_corpus import TextDocument, build_corpus
from rag.storage.s3 import S3Storage


class _WordCounter:
    identity: ClassVar[dict] = {"name": "s3-corpus-word-counter", "version": "1", "unit": "tokens"}

    def count(self, value: str) -> int:
        return len(value.split()) + 2


class _DeterministicEncoder:
    counter: ClassVar[_WordCounter] = _WordCounter()
    identity: ClassVar[dict] = {
        "name": "s3-corpus-deterministic-encoder",
        "dimension": 4,
        "passage_prefix": "",
        "query_prefix": "",
    }

    def canary_vectors(self) -> list[list[float]]:
        vec = np.asarray([0.5, 0.5, 0.5, 0.5], dtype=np.float32)
        return [vec.tolist()]

    def encode(self, texts, *, role: str, batch_size: int = 4, progress=None):
        rows = []
        for text in texts:
            v = float((len(text) % 13) + 1)
            vec = np.asarray([1.0, v, v * 0.5, 0.25], dtype=np.float32)
            vec /= np.linalg.norm(vec)
            rows.append(vec)
        return np.asarray(rows, dtype=np.float32), {"items": len(texts), "role": role}


def _build_sample_corpus(directory: Path) -> None:
    doc = TextDocument("doc-ver-1", "# Bài 1\n\nĐịnh lý Pythagore: a^2 + b^2 = c^2.\n" * 10)
    build_corpus(
        [doc],
        directory,
        encoder=_DeterministicEncoder(),
        max_tokens=48,
        source_projection="idp-canonical-projection-4",
    )


def test_s3_corpus_store_preserves_canary_uses_streaming_and_hydrates_cache(tmp_path):
    client = FakeS3()
    store = S3CorpusStore(S3Storage("lumi-ai-index", client=client))
    src = tmp_path / "built"
    _build_sample_corpus(src)
    assert (src / "embeddings" / "canary.json").is_file()

    ref = store.upload(
        src,
        generation_id="gen-1",
        document_version_id="doc-ver-1",
        attempt_id="attempt-1",
    )
    # Small files (<= 5 MiB) use single put_object instead of 3-call multipart;
    # manifest.json is still uploaded last.
    assert len(client.multipart_requests) == 0
    assert len(client.put_requests) >= 7
    assert client.put_requests[-1]["Key"] == ref.manifest_key
    assert ("lumi-ai-index", f"{ref.prefix}/embeddings/canary.json") in client.objects

    cache_root = tmp_path / "cache"
    hydrated = store.hydrate_to_cache(ref, cache_root)
    assert hydrated == cache_root.resolve() / "bundles" / ref.manifest_sha256
    assert (hydrated / "embeddings" / "canary.json").is_file()

    # Second hydrate is a local cache hit (zero S3 calls needed).
    before_objs = len(client.objects)
    assert store.hydrate_to_cache(ref, cache_root) == hydrated
    assert len(client.objects) == before_objs

    # Wiping local cache re-hydrates cleanly from S3 with identical SHA-256.
    shutil.rmtree(cache_root)
    rehydrated = store.hydrate_to_cache(ref, cache_root)
    assert (rehydrated / "manifest.json").read_bytes() == (src / "manifest.json").read_bytes()


def test_s3_corpus_store_rejects_tampered_payload_on_download(tmp_path):
    client = FakeS3()
    store = S3CorpusStore(S3Storage("lumi-ai-index", client=client))
    src = tmp_path / "built"
    _build_sample_corpus(src)
    ref = store.upload(
        src,
        generation_id="gen-1",
        document_version_id="doc-ver-1",
        attempt_id="attempt-1",
    )

    tampered_key = ("lumi-ai-index", f"{ref.prefix}/sources.json")
    client.objects[tampered_key] = (
        b"[]",
        {"sha256": hashlib.sha256(b"[]").hexdigest()},
        None,
    )
    with pytest.raises(ValueError, match="checksum mismatch"):
        store.download(ref, tmp_path / "restored")
