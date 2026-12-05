"""Dependency-free identity contract for one derived indexing result."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass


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
