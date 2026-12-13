"""Immutable local embedding generations for experiments, not a service DB.

Rows bind vectors to source/version/input hashes. A final checksum manifest is
the completion marker. No authorization, model migration or active-index switch
is inferred from a valid generation.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
from pathlib import Path

from ..chunking.atomic_io import atomic_write_bytes, atomic_write_text

STORE_VERSION = "idp-embedding-store-1"
_HASH = re.compile(r"[0-9a-f]{64}")


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def profile_id(profile):
    if not isinstance(profile, dict) or not profile:
        raise ValueError("nonempty encoder profile required")
    return _sha(_json(profile).encode())


def compatibility_profile_id(profile):
    if not isinstance(profile, dict) or not profile:
        raise ValueError("nonempty encoder profile required")
    from ..embedding.bge_embedding import compatible_encoder_identity

    reduced = {k: v for k, v in profile.items() if k != "canary_vector"}
    encoder = reduced.get("encoder")
    if isinstance(encoder, dict):
        reduced["encoder"] = compatible_encoder_identity(encoder)
    return _sha(_json(reduced).encode())


def _validate(rows, vectors, profile):
    import numpy as np
    if not isinstance(rows, list) or not rows:
        raise ValueError("nonempty row manifest required")
    ids = set()
    for row in rows:
        if not isinstance(row, dict) or any(not isinstance(row.get(k), str) or not row[k].strip()
                for k in ("chunk_id", "source_id", "chunk_export_id")):
            raise ValueError("row source/chunk identity missing")
        for key in ("source_sha256", "embedding_input_sha256"):
            if not isinstance(row.get(key), str) or not _HASH.fullmatch(row[key]):
                raise ValueError("row source/input hash missing")
        if type(row.get("input_tokens")) is not int or row["input_tokens"] < 1:
            raise ValueError("row token count missing")
        if row["chunk_id"] in ids:
            raise ValueError("duplicate chunk ID")
        ids.add(row["chunk_id"])
    if (not isinstance(vectors, np.ndarray) or vectors.dtype != np.float32 or vectors.ndim != 2
            or vectors.shape[0] != len(rows) or vectors.shape[1] < 1 or not np.isfinite(vectors).all()
            or not np.all((np.linalg.norm(vectors, axis=1) >= .999) & (np.linalg.norm(vectors, axis=1) <= 1.001))):
        raise ValueError("invalid row count, dtype, dimension or normalized vectors")
    dimension = profile.get("dimension")
    if type(dimension) is not int or dimension != vectors.shape[1]:
        raise ValueError("profile dimension differs from vectors")


def save_generation(directory, rows, vectors, profile):
    """Publish a new local generation; reject overwrites and partial reuse."""
    import numpy as np
    directory = Path(directory)
    pid = profile_id(profile)
    _validate(rows, vectors, profile)
    if directory.exists() and (not directory.is_dir() or any(directory.iterdir())):
        raise ValueError("generation directory must be new or empty")
    directory.mkdir(parents=True, exist_ok=True)
    dimension = vectors.shape[1]
    stream = io.BytesIO()
    np.save(stream, vectors, allow_pickle=False)
    vec_payload = stream.getvalue()
    del stream
    payload_sha256 = {"vectors.npy": _sha(vec_payload)}
    atomic_write_bytes(directory / "vectors.npy", vec_payload)
    del vec_payload

    rows_payload = "\n".join(_json(row) for row in rows).encode()
    payload_sha256["rows.jsonl"] = _sha(rows_payload)
    atomic_write_bytes(directory / "rows.jsonl", rows_payload)
    del rows_payload

    profile_payload = _json(profile).encode()
    payload_sha256["profile.json"] = _sha(profile_payload)
    atomic_write_bytes(directory / "profile.json", profile_payload)
    del profile_payload

    manifest = {"version": STORE_VERSION, "complete": True, "profile_id": pid,
        "rows": len(rows), "dimension": dimension, "dtype": "float32",
        "ordered_ids_sha256": _sha(_json([r["chunk_id"] for r in rows]).encode()),
        "payload_sha256": payload_sha256,
        "grants_authorization": False}
    atomic_write_text(directory / "manifest.json", _json(manifest))
    return manifest


def _read_npy_header(stream, np):
    version = np.lib.format.read_magic(stream)
    if version == (1, 0):
        return np.lib.format.read_array_header_1_0(stream)
    if version == (2, 0):
        return np.lib.format.read_array_header_2_0(stream)
    return np.lib.format._read_array_header(stream, version)


def load_generation(directory, *, expected_profile_id=None, expected_rows=None, load_vectors: bool = True):
    """Recheck completion, bytes, ordered source/input identities and vector shape."""
    import numpy as np
    directory = Path(directory)
    manifest = json.loads((directory / "manifest.json").read_text("utf-8"))
    if manifest.get("version") != STORE_VERSION or manifest.get("complete") is not True:
        raise ValueError("incomplete/unsupported embedding generation")
    names = {"vectors.npy", "rows.jsonl", "profile.json"}
    if set(manifest.get("payload_sha256", {})) != names:
        raise ValueError("invalid embedding payload contract")
    rows_bytes = (directory / "rows.jsonl").read_bytes()
    if _sha(rows_bytes) != manifest["payload_sha256"]["rows.jsonl"]:
        raise ValueError("embedding payload checksum mismatch")
    profile_bytes = (directory / "profile.json").read_bytes()
    if _sha(profile_bytes) != manifest["payload_sha256"]["profile.json"]:
        raise ValueError("embedding payload checksum mismatch")
    rows = [json.loads(line) for line in rows_bytes.decode("utf-8").split("\n") if line]
    del rows_bytes
    profile = json.loads(profile_bytes)
    del profile_bytes
    with (directory / "vectors.npy").open("rb") as vec_stream:
        if hashlib.file_digest(vec_stream, "sha256").hexdigest() != manifest["payload_sha256"]["vectors.npy"]:
            raise ValueError("embedding payload checksum mismatch")
        vec_stream.seek(0)
        if load_vectors:
            vectors = np.load(vec_stream, allow_pickle=False)
        else:
            vectors = None
            shape, fortran_order, dtype = _read_npy_header(vec_stream, np)
            if (
                fortran_order
                or dtype != np.dtype(np.float32)
                or len(shape) != 2
                or shape[0] != len(rows)
                or shape[1] <= 0
                or not isinstance(profile, dict)
                or profile.get("dimension") != shape[1]
            ):
                raise ValueError("invalid embedding vectors header")
            seen_ids = set()
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get("chunk_id"), str) or not row["chunk_id"]:
                    raise ValueError("invalid embedding row metadata")
                if row["chunk_id"] in seen_ids:
                    raise ValueError("duplicate embedding row chunk_id")
                seen_ids.add(row["chunk_id"])
            vector_dim = shape[1]
    if load_vectors:
        _validate(rows, vectors, profile)
        vector_dim = vectors.shape[1]
    pid = profile_id(profile)
    if (pid != manifest["profile_id"] or manifest["rows"] != len(rows)
            or manifest["dimension"] != vector_dim or manifest["dtype"] != "float32"
            or manifest["ordered_ids_sha256"] != _sha(_json([r["chunk_id"] for r in rows]).encode())
            or manifest.get("grants_authorization") is not False):
        raise ValueError("embedding manifest identity mismatch")
    if expected_profile_id is not None and expected_profile_id != pid:
        raise ValueError("encoder profile mismatch")
    if expected_rows is not None and expected_rows != rows:
        raise ValueError("source/input rows differ from current chunks or their order")
    return rows, vectors, profile, manifest
