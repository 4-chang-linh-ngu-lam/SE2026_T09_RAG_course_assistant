"""Query-serving composition over validated indexing artifacts."""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path

from ..chunking.chunking import CHUNKING_VERSION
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
def _profile_encoder_identity(
    profile_path: str,
    dev: int,
    ino: int,
    mtime_ns: int,
    ctime_ns: int,
    size: int,
) -> str | None:
    del dev, ino, mtime_ns, ctime_ns, size
    profile = json.loads(Path(profile_path).read_bytes())
    encoder = profile.get("encoder") if isinstance(profile, dict) else None
    if not isinstance(encoder, dict):
        return None
    return json.dumps(encoder, ensure_ascii=False, sort_keys=True)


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
        expected = json.dumps(dict(encoder.identity), ensure_ascii=False, sort_keys=True)
        profile_path = (Path(directory) / "embeddings" / "profile.json").resolve(strict=True)
        st = profile_path.stat()
        stored = _profile_encoder_identity(
            str(profile_path),
            st.st_dev,
            st.st_ino,
            st.st_mtime_ns,
            st.st_ctime_ns,
            st.st_size,
        )
        return stored is not None and stored == expected
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def load_retriever(directory, *, encoder, context_counter=None, config=None, reranker=None,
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
        chunk_validation=chunk_validation,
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
