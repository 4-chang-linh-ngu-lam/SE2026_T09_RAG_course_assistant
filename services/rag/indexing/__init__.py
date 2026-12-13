"""Immutable embedding/index-generation and corpus build helpers."""

from ..contracts.indexing import IndexingKey
from .artifact_store import ArtifactReference, S3CorpusStore
from .canonical_text import canonical_to_markdown, locate_spans_in_canonical
from .persistent import PersistentCorpusIndexer
from .rag_corpus import load_index_bundle

__all__ = [
    "ArtifactReference",
    "IndexingKey",
    "PersistentCorpusIndexer",
    "S3CorpusStore",
    "canonical_to_markdown",
    "load_index_bundle",
    "locate_spans_in_canonical",
]
