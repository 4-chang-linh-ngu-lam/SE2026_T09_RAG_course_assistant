"""Errors of the vector store, importable without the Qdrant client installed."""

from __future__ import annotations


class QdrantStoreError(RuntimeError):
    """Qdrant state does not match the corpus (retriable, not a corpus defect)."""
