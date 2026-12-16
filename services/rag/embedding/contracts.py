"""Shared pure-Python embedding identity, canary, and disk cache contracts."""

from __future__ import annotations

import hashlib
import io
import json
import math
import threading
from pathlib import Path

from ..chunking.atomic_io import atomic_write_bytes

_CACHE_LOCK = threading.Lock()
RUNTIME_ONLY_IDENTITY_KEYS = frozenset(
    {
        "intra_threads",
        "inter_threads",
        "cpu_mem_arena",
        "memory_pattern",
        "providers",
        # Where the model is served does not change its vectors (the canary check
        # still catches a different model); moving the endpoint must not orphan corpora.
        "endpoint_url",
    }
)
CANARY_TEXTS = (
    "Hệ thống giáo dục Lumi — vector kiểm chuẩn tiếng Việt.",
    "Phương trình bậc hai $ax^2 + bx + c = 0$ với $\\Delta = b^2 - 4ac$.",
    "Photosynthesis converts light energy into chemical energy in chloroplasts.",
)
CANARY_TEXT = CANARY_TEXTS[0]
CANARY_COSINE_MIN = 0.999


def compatible_encoder_identity(identity: dict) -> dict:
    return {k: v for k, v in dict(identity).items() if k not in RUNTIME_ONLY_IDENTITY_KEYS}


def encoder_identities_compatible(left: dict | None, right: dict | None) -> bool:
    if not isinstance(left, dict) or not isinstance(right, dict):
        return False
    return compatible_encoder_identity(left) == compatible_encoder_identity(right)


def _normalize_canary_list(value) -> list[list[float]] | None:
    if value is None:
        return None
    if isinstance(value, (list, tuple)) and value and isinstance(value[0], (int, float)):
        return [[float(x) for x in value]]
    if (
        isinstance(value, (list, tuple))
        and value
        and all(isinstance(row, (list, tuple)) and row for row in value)
    ):
        return [[float(x) for x in row] for row in value]
    return []


def compute_canary_vectors(encoder) -> list[list[float]] | None:
    if encoder is None:
        return None
    cached_multi = getattr(encoder, "_canary_vectors", None)
    if isinstance(cached_multi, list) and cached_multi:
        return [list(v) for v in cached_multi]
    fn_multi = getattr(encoder, "canary_vectors", None)
    if callable(fn_multi):
        vecs = _normalize_canary_list(fn_multi())
        if vecs:
            return vecs
    cached_single = getattr(encoder, "_canary_vector", None)
    if isinstance(cached_single, list) and cached_single:
        return [list(cached_single)]
    fn_single = getattr(encoder, "canary_vector", None)
    if callable(fn_single):
        vecs = _normalize_canary_list(fn_single())
        if vecs:
            return vecs
    return None


def compute_canary_vector(encoder) -> list[float] | None:
    vecs = compute_canary_vectors(encoder)
    return list(vecs[0]) if vecs else None


def canary_vectors_compatible(stored, current) -> bool:
    if stored is None or current is None:
        return True
    s_vecs = _normalize_canary_list(stored)
    c_vecs = _normalize_canary_list(current)
    if not s_vecs or not c_vecs:
        return False
    if len(s_vecs) == 1 and len(c_vecs) > 1:
        c_vecs = [c_vecs[0]]
    elif len(s_vecs) != len(c_vecs):
        return False
    for s_vec, c_vec in zip(s_vecs, c_vecs):
        if len(s_vec) != len(c_vec) or not s_vec:
            return False
        try:
            dot = sum(float(a) * float(b) for a, b in zip(s_vec, c_vec))
        except (TypeError, ValueError):
            return False
        if not math.isfinite(dot) or dot < CANARY_COSINE_MIN:
            return False
    return True


def file_sha256(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_cached_vector(cache_dir: Path, key: str, validator):
    """Load and verify an integrity-checked cached embedding vector, or return None."""
    import numpy as np

    path = cache_dir / f"{key}.npy"
    metadata_path = path.with_suffix(".json")
    with _CACHE_LOCK:
        if not (path.exists() and metadata_path.exists()):
            return None
        try:
            payload = path.read_bytes()
            metadata = json.loads(metadata_path.read_text("utf-8"))
            if (
                metadata == {"key": key, "vector_sha256": hashlib.sha256(payload).hexdigest()}
                and payload.startswith(b"\x93NUMPY")
            ):
                candidate = np.load(io.BytesIO(payload), allow_pickle=False)
                if validator(candidate):
                    return candidate
        except (OSError, ValueError, EOFError):
            return None
    return None


def write_cached_vector(cache_dir: Path, key: str, vector) -> None:
    """Atomically persist an embedding vector alongside its SHA-256 sidecar."""
    import numpy as np

    path = cache_dir / f"{key}.npy"
    stream = io.BytesIO()
    np.save(stream, vector, allow_pickle=False)
    payload = stream.getvalue()
    metadata_bytes = json.dumps(
        {"key": key, "vector_sha256": hashlib.sha256(payload).hexdigest()},
        sort_keys=True,
    ).encode()
    with _CACHE_LOCK:
        atomic_write_bytes(path, payload)
        atomic_write_bytes(path.with_suffix(".json"), metadata_bytes)
