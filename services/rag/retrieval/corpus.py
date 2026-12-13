"""Query-serving composition over validated indexing artifacts."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from ..chunking.chunking import CHUNKING_VERSION
from ..embedding.bge_embedding import (
    canary_vectors_compatible,
    compatible_encoder_identity,
    compute_canary_vectors,
)
from ..indexing.rag_corpus import input_counter, load_index_bundle
from .retrieval import TextRetriever


@lru_cache(maxsize=256)
def _manifest_chunking_is_current(
    manifest_path: str,
    dev: int,
    ino: int,
    mtime_ns: int,
    ctime_ns: int,
    size: int,
    chunking_version: str,
) -> bool:
    del dev, ino, mtime_ns, ctime_ns, size
    manifest = json.loads(Path(manifest_path).read_bytes())
    return isinstance(manifest, dict) and manifest.get("chunking_version") == chunking_version


def chunking_is_current(directory) -> bool:
    """Whether a corpus was chunked by the running chunker version.

    A cheap per-request staleness probe that reads only the small manifest,
    not a validation: a stale corpus fails load_retriever, so its index must be
    rebuilt from source. Corpora built before the manifest recorded a chunking
    version are stale by definition.
    """
    try:
        manifest_path = (Path(directory) / "manifest.json").resolve(strict=True)
        st = manifest_path.stat()
        return _manifest_chunking_is_current(
            str(manifest_path),
            st.st_dev,
            st.st_ino,
            st.st_mtime_ns,
            st.st_ctime_ns,
            st.st_size,
            CHUNKING_VERSION,
        )
    except (OSError, ValueError, TypeError):
        return False


@lru_cache(maxsize=256)
def _profile_encoder_and_canary(
    profile_path: str,
    dev: int,
    ino: int,
    mtime_ns: int,
    ctime_ns: int,
    size: int,
) -> tuple[str | None, tuple[float, ...] | None]:
    del dev, ino, mtime_ns, ctime_ns, size
    profile = json.loads(Path(profile_path).read_bytes())
    if not isinstance(profile, dict):
        return None, None
    encoder = profile.get("encoder")
    if not isinstance(encoder, dict):
        return None, None
    enc_json = json.dumps(
        compatible_encoder_identity(encoder),
        ensure_ascii=False,
        sort_keys=True,
    )
    canary = profile.get("canary_vector")
    canary_tuple = tuple(float(x) for x in canary) if isinstance(canary, list) else None
    return enc_json, canary_tuple


@lru_cache(maxsize=256)
def _canary_sidecar_vectors(
    canary_path: str,
    dev: int,
    ino: int,
    mtime_ns: int,
    ctime_ns: int,
    size: int,
) -> tuple[tuple[float, ...], ...] | None:
    del dev, ino, mtime_ns, ctime_ns, size
    payload = json.loads(Path(canary_path).read_bytes())
    raw = payload.get("vectors") if isinstance(payload, dict) else None
    if not isinstance(raw, list) or not raw:
        return None
    out: list[tuple[float, ...]] = []
    for vec in raw:
        if not isinstance(vec, list) or not vec:
            return None
        out.append(tuple(float(x) for x in vec))
    return tuple(out)


@lru_cache(maxsize=256)
def _manifest_projection_version(
    manifest_path: str, dev: int, ino: int, mtime_ns: int, ctime_ns: int, size: int
) -> str | None:
    del dev, ino, mtime_ns, ctime_ns, size
    manifest = json.loads(Path(manifest_path).read_bytes())
    value = manifest.get("projection_version") if isinstance(manifest, dict) else None
    return value if isinstance(value, str) else None


def projection_is_current(directory, projection_version: str) -> bool:
    """Whether a corpus was built from text of ``projection_version`` (absent = stale)."""
    if not isinstance(projection_version, str) or not projection_version:
        return False
    try:
        manifest_path = (Path(directory) / "manifest.json").resolve(strict=True)
        st = manifest_path.stat()
        return _manifest_projection_version(
            str(manifest_path), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size
        ) == projection_version
    except (OSError, ValueError, TypeError):
        return False


def corpus_is_compatible(directory, *, encoder=None, projection_version=None) -> bool:
    """Whether a corpus matches current chunking, active encoder and (if given) projection."""
    if not chunking_is_current(directory):
        return False
    if projection_version is not None and not projection_is_current(directory, projection_version):
        return False
    if encoder is None:
        return True
    try:
        expected = json.dumps(
            compatible_encoder_identity(dict(encoder.identity)),
            ensure_ascii=False,
            sort_keys=True,
        )
        profile_path = (Path(directory) / "embeddings" / "profile.json").resolve(strict=True)
        st = profile_path.stat()
        stored, legacy_canary = _profile_encoder_and_canary(
            str(profile_path),
            st.st_dev,
            st.st_ino,
            st.st_mtime_ns,
            st.st_ctime_ns,
            st.st_size,
        )
        if stored is None or stored != expected:
            return False
        stored_canaries = None
        canary_path = Path(directory) / "embeddings" / "canary.json"
        if canary_path.exists():
            cst = canary_path.resolve(strict=True).stat()
            cached_vecs = _canary_sidecar_vectors(
                str(canary_path.resolve()),
                cst.st_dev,
                cst.st_ino,
                cst.st_mtime_ns,
                cst.st_ctime_ns,
                cst.st_size,
            )
            # An existing but empty/corrupt canary.json must fail closed, never fall back to legacy None.
            stored_canaries = [list(v) for v in cached_vecs] if cached_vecs is not None else []
        if stored_canaries is None and legacy_canary is not None:
            stored_canaries = [list(legacy_canary)]
        if stored_canaries is None:
            return True
        return canary_vectors_compatible(stored_canaries, compute_canary_vectors(encoder))
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def load_retriever(directory, *, encoder, context_counter=None, config=None, reranker=None,
                   dense_backend=None, load_vectors: bool | None = None,
                   chunk_validation="fast"):
    """Build a retriever from a validated immutable corpus generation.

    build_corpus fully validated the chunks; loading rechecks every invariant
    except re-deriving boundaries, unless chunk_validation="full".
    """
    loaded = load_index_bundle(directory)
    retriever = TextRetriever(
        loaded["bundles"],
        sources=loaded["sources"],
        generation_dir=loaded["generation_dir"],
        encoder=encoder,
        chunk_counter=input_counter(encoder),
        context_counter=context_counter,
        config=config,
        reranker=reranker,
        dense_backend=dense_backend,
        load_vectors=load_vectors,
        chunk_validation=chunk_validation,
        _copy_bundles=False,
    )
    manifest = loaded["manifest"]
    try:
        mismatch = (
            retriever.identity["profile_id"] != manifest["profile_id"]
            or len(retriever.row_ids) != manifest["eligible_children"]
            or len(retriever.children) != manifest["children"]
        )
    except KeyError as error:
        raise ValueError("corpus manifest differs from current index") from error
    if mismatch:
        raise ValueError("corpus manifest differs from current index")
    return retriever, loaded["sources"], manifest
