from __future__ import annotations

import json
import os
import uuid

import pytest

from services.rag.chunking.atomic_io import atomic_write_bytes
from services.rag.indexing.embedding_store import load_generation
from services.rag.indexing.qdrant_store import QdrantCorpusIndex, collection_name
from services.rag.indexing.rag_corpus import TextDocument, build_corpus
from services.rag.retrieval.corpus import load_retriever
from services.rag.search.retrieval_plan import SearchRequest
from services.rag.tests.test_data_artifact_store import Encoder


@pytest.mark.integration
def test_qdrant_upload_filter_and_existing_retriever_backend(tmp_path):
    if not os.environ.get("QDRANT_URL"):
        pytest.skip("QDRANT_URL is not configured")
    from qdrant_client import QdrantClient

    generation_id = uuid.uuid4()
    document_version_id = uuid.uuid4().hex
    directory = tmp_path / "corpus"
    document = TextDocument(
        document_version_id,
        "# Bài 1\n\n" + "\n\n".join(
            f"Nội dung {index}: nước sôi ở 100 °C. " * index
            for index in range(1, 6)
        ),
    )
    build_corpus([document], directory, encoder=Encoder(), max_tokens=40)
    manifest_path = directory / "manifest.json"
    manifest = json.loads(manifest_path.read_text("utf-8"))
    manifest["document_version_id"] = document_version_id
    manifest["generation_id"] = str(generation_id)
    atomic_write_bytes(manifest_path, json.dumps(manifest).encode())
    rows, vectors, _, _ = load_generation(directory / "embeddings")
    collection = collection_name(generation_id)
    client = QdrantClient(url=os.environ["QDRANT_URL"])
    index = QdrantCorpusIndex(client)
    try:
        result = index.upload(directory, generation_id=generation_id)
        assert result["points"] == len(rows)
        assert index.upload(directory, generation_id=generation_id)["points"] == len(rows)
        backend = index.backend(
            generation_id=generation_id,
            encoder_profile_id=result["profile_id"],
        )
        matches = backend.search(
            vectors[0], document_version_ids=[document_version_id], limit=3
        )
        assert matches
        assert matches[0][0] == rows[0]["chunk_id"]
        assert backend.search(vectors[0], document_version_ids=["other"], limit=3) == []

        baseline, _, _ = load_retriever(directory, encoder=Encoder())
        expected = baseline.retrieve(
            SearchRequest(query="Nước sôi"),
            authorize=lambda: set(baseline.children),
        )
        retriever, _, _ = load_retriever(
            directory,
            encoder=Encoder(),
            dense_backend=backend,
        )
        result = retriever.retrieve(
            SearchRequest(query="Nước sôi"),
            authorize=lambda: set(retriever.children),
        )
        assert result["ranked_child_ids"] == expected["ranked_child_ids"]
        assert result["trace"]["passes"]
    finally:
        client.delete_collection(collection)
        client.close()
