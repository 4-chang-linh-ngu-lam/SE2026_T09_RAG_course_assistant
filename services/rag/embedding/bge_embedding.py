"""Local CPU dense BGE-M3 ONNX adapter for controlled offline experiments.

No downloader, inference API, GPU, sparse head or remote code. The producer of an
ONNX export and its precision must be recorded; no FP32 parity is implied.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import threading
import time
from pathlib import Path

from ..chunking.atomic_io import atomic_write_bytes
from ..chunking.token_budget import LocalTokenizer

_CACHE_LOCK = threading.Lock()
RUNTIME_ONLY_IDENTITY_KEYS = frozenset(
    {
        "intra_threads",
        "inter_threads",
        "cpu_mem_arena",
        "memory_pattern",
        "providers",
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
    if isinstance(value, (list, tuple)) and value and all(isinstance(row, (list, tuple)) and row for row in value):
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


class OnnxBgeM3:
    def __init__(
        self,
        model_path,
        tokenizer_path,
        *,
        provenance,
        threads=2,
        max_tokens=512,
        cpu_mem_arena: bool = False,
        memory_pattern: bool = False,
    ):
        import numpy as np
        import onnxruntime as ort
        if type(threads) is not int or not 1 <= threads <= 16:
            raise ValueError("threads must be an integer in 1..16")
        if type(max_tokens) is not int or not 8 <= max_tokens <= 8192:
            raise ValueError("max_tokens must be an integer in 8..8192")
        if type(cpu_mem_arena) is not bool or type(memory_pattern) is not bool:
            raise ValueError("cpu_mem_arena and memory_pattern must be booleans")
        if not isinstance(provenance, dict) or any(not isinstance(provenance.get(k), str)
                                                  or not provenance[k] for k in ("repo", "revision", "variant")):
            raise ValueError("artifact repo, immutable revision and variant must be declared")
        model_path, tokenizer_path = Path(model_path).resolve(strict=True), Path(tokenizer_path).resolve(strict=True)
        self.np, self.max_tokens = np, max_tokens
        self.counter = LocalTokenizer(tokenizer_path)
        self.tokenizer = self.counter._tokenizer
        self.pad = self.tokenizer.token_to_id("<pad>")
        if self.pad is None:
            raise ValueError("BGE-M3 tokenizer must define <pad>")
        self.eos = self.tokenizer.token_to_id("</s>") or self.tokenizer.token_to_id("[SEP]")
        self._canary_vectors: list[list[float]] | None = None
        self._canary_vector: list[float] | None = None
        options = ort.SessionOptions()
        options.intra_op_num_threads, options.inter_op_num_threads = threads, 1
        options.enable_cpu_mem_arena = cpu_mem_arena
        options.enable_mem_pattern = memory_pattern
        self.session = ort.InferenceSession(str(model_path), sess_options=options, providers=["CPUExecutionProvider"])
        if self.session.get_providers() != ["CPUExecutionProvider"]:
            raise RuntimeError("CPU-only provider was not established")
        names = {item.name for item in self.session.get_inputs()}
        if not {"input_ids", "attention_mask"} <= names or names - {"input_ids", "attention_mask", "token_type_ids"}:
            raise ValueError("unsupported BGE encoder input contract")
        self.input_names = names
        self.identity = {"adapter": "idp-bge-m3-onnx-dense-1", "model": "BAAI/bge-m3",
            "artifact_provenance": {k: provenance[k] for k in ("repo", "revision", "variant")},
            "model_sha256": file_sha256(model_path), "tokenizer_sha256": file_sha256(tokenizer_path),
            "onnxruntime": ort.__version__, "tokenizers": self.counter.identity["runtime_version"],
            "providers": self.session.get_providers(), "intra_threads": threads, "inter_threads": 1,
            "cpu_mem_arena": cpu_mem_arena, "memory_pattern": memory_pattern, "dimension": 1024,
        "pooling": "cls_l2", "max_input_tokens": max_tokens, "query_prefix": "", "passage_prefix": ""}

    def canary_vectors(self) -> list[list[float]]:
        if self._canary_vectors is None:
            vectors, _ = self.encode(list(CANARY_TEXTS), role="query", batch_size=len(CANARY_TEXTS))
            self._canary_vectors = [[float(x) for x in row.tolist()] for row in vectors]
            self._canary_vector = list(self._canary_vectors[0])
        return [list(v) for v in self._canary_vectors]

    def canary_vector(self) -> list[float]:
        return list(self.canary_vectors()[0])

    def _validate(self, value):
        np = self.np
        return (value.shape == (1024,) and value.dtype == np.float32 and np.isfinite(value).all()
                and .999 <= np.linalg.norm(value) <= 1.001)

    def encode(self, texts, *, role, cache_dir=None, cache_queries=False, batch_size=4, progress=None):
        np = self.np
        if role not in {"query", "passage"} or type(batch_size) is not int or not 1 <= batch_size <= 128:
            raise ValueError("valid role and batch_size in 1..128 required")
        if not isinstance(texts, (list, tuple)) or any(not isinstance(t, str) or not t.strip() for t in texts):
            raise ValueError("nonempty text inputs required")
        cache = Path(cache_dir) if cache_dir and (role == "passage" or cache_queries) else None
        if cache:
            cache.mkdir(parents=True, exist_ok=True)
        profile = json.dumps(compatible_encoder_identity(self.identity), sort_keys=True, allow_nan=False)
        vectors, pending_by_key, counts = [None] * len(texts), {}, []
        cached_in_call = {}
        cache_hits = 0
        truncated_queries = 0
        started = time.perf_counter()
        for index, text in enumerate(texts):
            ids = self.tokenizer.encode(text, add_special_tokens=True).ids
            if len(ids) > self.max_tokens:
                if role != "query":
                    raise ValueError(f"BGE input {index} exceeds {self.max_tokens} tokens; truncation is forbidden")
                eos_id = self.eos if self.eos is not None else ids[-1]
                ids = ids[: self.max_tokens - 1] + [eos_id]
                truncated_queries += 1
            counts.append(len(ids))
            key = hashlib.sha256((profile + role + "\0" + text).encode()).hexdigest()
            if key in cached_in_call:
                vectors[index] = cached_in_call[key]
                cache_hits += 1
                continue
            if cache:
                value = read_cached_vector(cache, key, self._validate)
                if value is not None:
                    vectors[index] = value
                    cached_in_call[key] = value
                    cache_hits += 1
                    continue
            if key in pending_by_key:
                pending_by_key[key][0].append(index)
            else:
                pending_by_key[key] = ([index], ids)
        pending = list(pending_by_key.values())
        # Sorting affects padding only. Write vectors back by their original ID.
        pending.sort(key=lambda item: (len(item[1]), item[0][0]))
        for begin in range(0, len(pending), batch_size):
            batch = pending[begin:begin + batch_size]
            width = max(len(ids) for _, ids in batch)
            ids_array = np.full((len(batch), width), self.pad, dtype=np.int64)
            mask = np.zeros_like(ids_array)
            for row, (_, ids) in enumerate(batch):
                ids_array[row, :len(ids)], mask[row, :len(ids)] = ids, 1
            available = {"input_ids": ids_array, "attention_mask": mask,
                         "token_type_ids": np.zeros_like(ids_array)}
            hidden = self.session.run(None, {name: available[name] for name in self.input_names})[0]
            if hidden.ndim != 3 or hidden.shape[:2] != ids_array.shape or hidden.shape[-1] != 1024:
                raise ValueError("expected BGE token hidden states [batch, tokens, 1024]")
            pooled = hidden[:, 0, :].astype(np.float32)
            norms = np.linalg.norm(pooled, axis=1, keepdims=True)
            if not np.isfinite(pooled).all() or np.any(norms <= 1e-12):
                raise ValueError("invalid BGE CLS output")
            pooled = pooled / norms
            for row, (indices, _) in enumerate(batch):
                value = pooled[row]
                if not self._validate(value):
                    raise ValueError("invalid BGE vector")
                for index in indices:
                    vectors[index] = value
                if cache:
                    first_key = hashlib.sha256((profile + role + "\0" + texts[indices[0]]).encode()).hexdigest()
                    write_cached_vector(cache, first_key, value)
            if progress:
                progress(min(begin + batch_size, len(pending)), len(pending))
        return np.stack(vectors) if vectors else np.empty((0, 1024), dtype=np.float32), {
            "seconds": time.perf_counter() - started, "items": len(texts), "cache_hits": cache_hits,
            "input_tokens": sum(counts), "max_input_tokens_observed": max(counts, default=0),
            "batch_size": batch_size, "truncated_queries": truncated_queries}
