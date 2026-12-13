"""Dependency-free identity contract for one derived indexing result."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from ..embedding.bge_embedding import compatible_encoder_identity

_UNSET = object()


def _canary_sha256(canary_vectors) -> str | None:
    if canary_vectors is None:
        return None
    payload = json.dumps(
        canary_vectors,
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def build_indexing_identity(
    *,
    encoder_identity: dict,
    chunk_max_tokens: int,
    batch_size: int,
    chunking_version: str | None = None,
    projection_version: str | None | object = _UNSET,
    source_format: str = "markdown",
    canary_sha256: str | None = None,
    canary_vectors=None,
) -> dict:
    """Build deterministic indexing identity hashing chunking, projection, encoder, and canary."""
    if not isinstance(encoder_identity, dict) or not encoder_identity:
        raise ValueError("encoder_identity dict required")
    if type(chunk_max_tokens) is not int or chunk_max_tokens < 8:
        raise ValueError("chunk_max_tokens must be an integer >= 8")
    if type(batch_size) is not int or batch_size < 1:
        raise ValueError("batch_size must be a positive integer")
    if chunking_version is None:
        from ..chunking.chunking import CHUNKING_VERSION

        chunking_version = CHUNKING_VERSION
    if projection_version is _UNSET:
        from ..indexing.canonical_text import PROJECTION_VERSION

        projection_version = PROJECTION_VERSION
    if canary_sha256 is not None:
        if not isinstance(canary_sha256, str) or len(canary_sha256) != 64:
            raise ValueError("canary_sha256 must be a 64-char hex digest")
        bytes.fromhex(canary_sha256)
        canary_digest = canary_sha256.lower()
    else:
        canary_digest = _canary_sha256(canary_vectors)

    return {
        "schema": "lumi-indexing-identity-1",
        "source_format": source_format,
        "chunking_version": chunking_version,
        "projection_version": projection_version,
        "chunk_max_tokens": chunk_max_tokens,
        "embedding": {
            "batch_size": batch_size,
            **compatible_encoder_identity(encoder_identity),
        },
        "canary_sha256": canary_digest,
    }


@dataclass(frozen=True)
class IndexingKey:
    document_version_id: str
    canonical_sha256: str
    indexing_identity: dict

    def __post_init__(self):
        if not isinstance(self.document_version_id, str) or not self.document_version_id.strip():
            raise ValueError("document_version_id required")
        if len(self.document_version_id) > 128:
            raise ValueError("document_version_id is too long")
        if len(self.canonical_sha256) != 64:
            raise ValueError("SHA-256 hex digest required")
        try:
            bytes.fromhex(self.canonical_sha256)
        except ValueError as error:
            raise ValueError("SHA-256 hex digest required") from error
        object.__setattr__(self, "canonical_sha256", self.canonical_sha256.lower())
        if not isinstance(self.indexing_identity, dict) or not self.indexing_identity:
            raise ValueError("indexing_identity required")

    @property
    def identity_hash(self) -> str:
        payload = json.dumps(
            self.indexing_identity,
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode()).hexdigest()
