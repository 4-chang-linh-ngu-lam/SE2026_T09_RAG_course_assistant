"""Derived Qdrant collections and dense backends with grouped per-version recall."""

from __future__ import annotations

import hashlib
import threading
import uuid
from pathlib import Path

from qdrant_client.http import models

from .embedding_store import load_generation, profile_id
from .rag_corpus import load_index_bundle
from .store_errors import QdrantStoreError

_POINT_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "lumi:qdrant:point:v1")
# ADR-002 §2.4; classes with more documents than max_groups are searched in batches.
DEFAULT_MAX_GROUPS = 256
DEFAULT_OVERFETCH_FACTOR = 2
DEFAULT_EXACT_THRESHOLD = 10000


def collection_name(generation_id: uuid.UUID | str) -> str:
    return f"lumi_{uuid.UUID(str(generation_id)).hex}"


def _point_id(generation_id: uuid.UUID | str, chunk_id: str) -> str:
    return str(uuid.uuid5(_POINT_NAMESPACE, f"{generation_id}:{chunk_id}"))


def _to_vector_list(query_vector) -> list[float]:
    if hasattr(query_vector, "tolist"):
        return query_vector.tolist()
    return [float(x) for x in query_vector]


def _vector_cache_key(query_vector) -> str:
    import numpy as np

    arr = np.asarray(query_vector, dtype=np.float32)
    return hashlib.sha256(arr.tobytes()).hexdigest()


class QdrantDenseBackend:
    """Generation-scoped dense backend delegating to grouped Qdrant recall."""

    def __init__(
        self,
        client,
        *,
        collection: str,
        generation_id: uuid.UUID | str,
        encoder_profile_id: str,
        corpus_index: QdrantCorpusIndex | None = None,
        max_groups: int = DEFAULT_MAX_GROUPS,
        overfetch_factor: int = DEFAULT_OVERFETCH_FACTOR,
        exact_threshold: int = DEFAULT_EXACT_THRESHOLD,
    ):
        self.client = client
        self.collection = collection
        self.generation_id = uuid.UUID(str(generation_id))
        self.corpus_index = corpus_index or QdrantCorpusIndex(
            client,
            max_groups=max_groups,
            overfetch_factor=overfetch_factor,
            exact_threshold=exact_threshold,
        )
        self.max_groups = max_groups
        self.overfetch_factor = overfetch_factor
        self.exact_threshold = exact_threshold
        self.identity = {
            "type": "qdrant",
            "collection": collection,
            "generation_id": str(self.generation_id),
            "encoder_profile_id": encoder_profile_id,
        }

    def search(
        self, query_vector, *, document_version_ids: list[str], limit: int
    ) -> list[tuple[str, float]]:
        return self.corpus_index.search_grouped(
            generation_id=self.generation_id,
            query_vector=query_vector,
            document_version_ids=document_version_ids,
            limit=limit,
            max_groups=self.max_groups,
            overfetch_factor=self.overfetch_factor,
            exact_threshold=self.exact_threshold,
        )


class MultiGenerationQdrantDenseBackend:
    """Dense backend routing authorized document_version_ids to their Qdrant collections."""

    def __init__(
        self,
        client,
        *,
        version_to_generation: dict[str, str],
        encoder_profile_id: str,
        corpus_index: QdrantCorpusIndex | None = None,
        max_groups: int = DEFAULT_MAX_GROUPS,
        overfetch_factor: int = DEFAULT_OVERFETCH_FACTOR,
        exact_threshold: int = DEFAULT_EXACT_THRESHOLD,
    ):
        self.client = client
        self.corpus_index = corpus_index or QdrantCorpusIndex(
            client,
            max_groups=max_groups,
            overfetch_factor=overfetch_factor,
            exact_threshold=exact_threshold,
        )
        self.version_to_generation = {
            str(vid): str(uuid.UUID(str(gid)))
            for vid, gid in version_to_generation.items()
        }
        self.max_groups = max_groups
        self.overfetch_factor = overfetch_factor
        self.exact_threshold = exact_threshold
        collections = sorted(
            {collection_name(gid) for gid in self.version_to_generation.values()}
        )
        self.identity = {
            "type": "qdrant_multi",
            "collections": collections,
            "encoder_profile_id": encoder_profile_id,
        }

    def search(
        self, query_vector, *, document_version_ids: list[str], limit: int
    ) -> list[tuple[str, float]]:
        if not document_version_ids or limit <= 0:
            return []
        by_generation: dict[str, list[str]] = {}
        for vid in document_version_ids:
            gid = self.version_to_generation.get(str(vid))
            if gid is not None:
                by_generation.setdefault(gid, []).append(str(vid))
        if not by_generation:
            return []
        scored: dict[str, float] = {}
        for gid, vids in by_generation.items():
            hits = self.corpus_index.search_grouped(
                generation_id=gid,
                query_vector=query_vector,
                document_version_ids=vids,
                limit=limit,
                max_groups=self.max_groups,
                overfetch_factor=self.overfetch_factor,
                exact_threshold=self.exact_threshold,
            )
            for cid, score in hits:
                if cid not in scored or score > scored[cid]:
                    scored[cid] = score
        ranked = sorted(scored.items(), key=lambda item: (-item[1], item[0]))
        return ranked[:limit]


class PrefetchedDenseBackend:
    """In-memory dense backend fed by pre-fetched grouped Qdrant scores."""

    def __init__(
        self,
        prefetched: dict[str, list[tuple[str, float]]] | list[tuple[str, float]] | None = None,
        *,
        generation_id: uuid.UUID | str,
        encoder_profile_id: str,
        chunk_to_version: dict[str, str] | None = None,
        fallback: QdrantDenseBackend | MultiGenerationQdrantDenseBackend | None = None,
    ):
        self.generation_id = uuid.UUID(str(generation_id))
        self.chunk_to_version = (
            {str(k): str(v) for k, v in chunk_to_version.items()}
            if chunk_to_version is not None
            else None
        )
        self.fallback = fallback
        self._lock = threading.Lock()
        self._global_scores: list[tuple[str, float]] | None = None
        self._by_vector_key: dict[str, list[tuple[str, float]]] = {}
        if isinstance(prefetched, list):
            self._global_scores = [(str(cid), float(score)) for cid, score in prefetched]
        elif isinstance(prefetched, dict):
            self._by_vector_key = {
                str(k): [(str(cid), float(score)) for cid, score in hits]
                for k, hits in prefetched.items()
            }
        self.identity = {
            "type": "qdrant_prefetched",
            "generation_id": str(self.generation_id),
            "encoder_profile_id": encoder_profile_id,
        }

    def search(
        self, query_vector, *, document_version_ids: list[str], limit: int
    ) -> list[tuple[str, float]]:
        if not document_version_ids or limit <= 0:
            return []
        allowed_versions = {str(v) for v in document_version_ids}
        vkey = _vector_cache_key(query_vector)
        with self._lock:
            hits = self._by_vector_key.get(vkey)
            if hits is None:
                hits = self._global_scores
        if hits is None:
            if self.fallback is None:
                return []
            fetched = self.fallback.search(
                query_vector,
                document_version_ids=document_version_ids,
                limit=limit,
            )
            with self._lock:
                self._by_vector_key[vkey] = list(fetched)
            return list(fetched)

        filtered: dict[str, float] = {}
        for cid, score in hits:
            if self.chunk_to_version is not None:
                version = self.chunk_to_version.get(cid)
                if version not in allowed_versions:
                    continue
            fscore = float(score)
            if cid not in filtered or fscore > filtered[cid]:
                filtered[cid] = fscore
        ranked = sorted(filtered.items(), key=lambda item: (-item[1], item[0]))
        return ranked[:limit]


class QdrantCorpusIndex:
    """Manages per-generation Qdrant collections and grouped dense search."""

    def __init__(
        self,
        client,
        *,
        max_groups: int = DEFAULT_MAX_GROUPS,
        overfetch_factor: int = DEFAULT_OVERFETCH_FACTOR,
        exact_threshold: int = DEFAULT_EXACT_THRESHOLD,
    ):
        if type(max_groups) is not int or max_groups < 1:
            raise ValueError("max_groups must be a positive integer")
        if type(overfetch_factor) is not int or overfetch_factor < 1:
            raise ValueError("overfetch_factor must be a positive integer")
        if type(exact_threshold) is not int or exact_threshold < 0:
            raise ValueError("exact_threshold must be a non-negative integer")
        self.client = client
        self.max_groups = max_groups
        self.overfetch_factor = overfetch_factor
        self.exact_threshold = exact_threshold

    def ensure_collection(
        self, *, generation_id: uuid.UUID | str, dimension: int
    ) -> str:
        generation_id = uuid.UUID(str(generation_id))
        collection = collection_name(generation_id)
        if not self.client.collection_exists(collection):
            self.client.create_collection(
                collection_name=collection,
                vectors_config=models.VectorParams(
                    size=dimension, distance=models.Distance.COSINE
                ),
            )
        info = self.client.get_collection(collection)
        params = info.config.params.vectors
        if params.size != dimension or params.distance != models.Distance.COSINE:
            raise QdrantStoreError("Qdrant collection vector contract differs from corpus")
        payload_schema = getattr(info, "payload_schema", None) or {}
        if "document_version_id" not in payload_schema:
            self.client.create_payload_index(
                collection_name=collection,
                field_name="document_version_id",
                field_schema=models.PayloadSchemaType.KEYWORD,
                wait=True,
            )
        return collection

    def upload(self, directory: str | Path, *, generation_id: uuid.UUID | str) -> dict:
        loaded = load_index_bundle(directory)
        rows, vectors, profile, _ = load_generation(loaded["generation_dir"])
        generation_id = uuid.UUID(str(generation_id))
        collection = self.ensure_collection(
            generation_id=generation_id, dimension=vectors.shape[1]
        )
        document_version_id = loaded["manifest"].get("document_version_id")
        if not document_version_id:
            raise ValueError("corpus manifest lacks document_version_id")
        points = []
        for row, vector in zip(rows, vectors, strict=True):
            points.append(
                models.PointStruct(
                    id=_point_id(generation_id, row["chunk_id"]),
                    vector=vector.tolist(),
                    payload={
                        **row,
                        "document_version_id": document_version_id,
                        "generation_id": str(generation_id),
                    },
                )
            )
        for start in range(0, len(points), 128):
            self.client.upsert(
                collection_name=collection,
                points=points[start : start + 128],
                wait=True,
            )
        version_filter = models.FieldCondition(
            key="document_version_id",
            match=models.MatchValue(value=document_version_id),
        )
        # Re-indexing a version (approved held blocks, new chunker or projection)
        # yields different chunk ids: drop the version's points that the new
        # bundle no longer has, after the new ones are in, so readers never see
        # an empty version and the count below matches the corpus.
        new_ids = [point.id for point in points]
        stale_filter = models.Filter(
            must=[version_filter],
            must_not=[models.HasIdCondition(has_id=new_ids)] if new_ids else [],
        )
        self.client.delete(
            collection_name=collection,
            points_selector=models.FilterSelector(filter=stale_filter),
            wait=True,
        )
        count = self.client.count(
            collection_name=collection,
            count_filter=models.Filter(must=[version_filter]),
            exact=True,
        ).count
        if count != len(rows):
            raise QdrantStoreError("Qdrant point count differs from corpus rows")
        return {
            "collection": collection,
            "generation_id": str(generation_id),
            "document_version_id": document_version_id,
            "points": count,
            "profile_id": profile_id(profile),
        }

    def search_grouped(
        self,
        *,
        generation_id: uuid.UUID | str,
        query_vector,
        document_version_ids: list[str],
        limit: int,
        max_groups: int | None = None,
        overfetch_factor: int | None = None,
        exact_threshold: int | None = None,
        per_version: bool = False,
    ) -> list[tuple[str, float]]:
        """Top ``limit`` chunks across the versions, or per version with ``per_version``.

        ``per_version`` keeps each version's own top ``limit``, so one strong
        document cannot crowd every other granted document out of dense recall.
        """
        vids = list(dict.fromkeys(str(v) for v in document_version_ids if v))
        if not vids or limit <= 0:
            return []
        eff_max_groups = (
            self.max_groups if max_groups is None else int(max_groups)
        )
        eff_overfetch = (
            self.overfetch_factor if overfetch_factor is None else int(overfetch_factor)
        )
        eff_exact_threshold = (
            self.exact_threshold if exact_threshold is None else int(exact_threshold)
        )
        if eff_max_groups < 1 or eff_overfetch < 1 or eff_exact_threshold < 0:
            raise ValueError("invalid grouped search parameters")

        generation_id = uuid.UUID(str(generation_id))
        collection = collection_name(generation_id)
        vector = _to_vector_list(query_vector)
        depth = int(limit)
        group_size = depth * eff_overfetch
        scored: dict[str, float] = {}
        by_version: dict[str, dict[str, float]] = {}

        for start in range(0, len(vids), eff_max_groups):
            batch = vids[start : start + eff_max_groups]
            batch_set = set(batch)
            batch_filter = models.Filter(
                must=[
                    models.FieldCondition(
                        key="document_version_id",
                        match=models.MatchAny(any=batch),
                    )
                ]
            )
            search_params = None
            if eff_exact_threshold > 0:
                authorized_count = self.client.count(
                    collection_name=collection,
                    count_filter=batch_filter,
                    exact=True,
                ).count
                if authorized_count < eff_exact_threshold:
                    search_params = models.SearchParams(exact=True)

            response = self.client.query_points_groups(
                collection_name=collection,
                query=vector,
                group_by="document_version_id",
                query_filter=batch_filter,
                limit=min(len(batch), eff_max_groups),
                group_size=group_size,
                with_payload=True,
                with_vectors=False,
                search_params=search_params,
            )
            for group in response.groups:
                for hit in group.hits:
                    payload = hit.payload or {}
                    if payload.get("document_version_id") not in batch_set:
                        continue
                    cid = payload.get("chunk_id")
                    if not isinstance(cid, str):
                        continue
                    score = float(hit.score)
                    if cid not in scored or score > scored[cid]:
                        scored[cid] = score
                    bucket = by_version.setdefault(payload["document_version_id"], {})
                    if cid not in bucket or score > bucket[cid]:
                        bucket[cid] = score

        if per_version:
            kept: dict[str, float] = {}
            for bucket in by_version.values():
                top = sorted(bucket.items(), key=lambda item: (-item[1], item[0]))[:depth]
                for cid, score in top:
                    if cid not in kept or score > kept[cid]:
                        kept[cid] = score
            return sorted(kept.items(), key=lambda item: (-item[1], item[0]))
        ranked = sorted(scored.items(), key=lambda item: (-item[1], item[0]))
        return ranked[:depth]

    def delete_version(
        self, *, generation_id: uuid.UUID | str, document_version_id: str
    ) -> int:
        collection = collection_name(generation_id)
        if not self.client.collection_exists(collection):
            return 0
        condition = models.FieldCondition(
            key="document_version_id",
            match=models.MatchValue(value=document_version_id),
        )
        before = self.client.count(
            collection_name=collection,
            count_filter=models.Filter(must=[condition]),
            exact=True,
        ).count
        self.client.delete(
            collection_name=collection,
            points_selector=models.Filter(must=[condition]),
            wait=True,
        )
        remaining = self.client.count(
            collection_name=collection,
            count_filter=models.Filter(must=[condition]),
            exact=True,
        ).count
        if remaining:
            raise RuntimeError("Qdrant document points remain after deletion")
        return before

    def delete_collection(self, *, generation_id: uuid.UUID | str) -> bool:
        collection = collection_name(generation_id)
        if not self.client.collection_exists(collection):
            return False
        self.client.delete_collection(collection_name=collection)
        return True

    def backend(
        self,
        *,
        generation_id: uuid.UUID | str,
        encoder_profile_id: str,
        max_groups: int | None = None,
        overfetch_factor: int | None = None,
        exact_threshold: int | None = None,
    ) -> QdrantDenseBackend:
        generation_id = uuid.UUID(str(generation_id))
        return QdrantDenseBackend(
            self.client,
            collection=collection_name(generation_id),
            generation_id=generation_id,
            encoder_profile_id=encoder_profile_id,
            corpus_index=self,
            max_groups=self.max_groups if max_groups is None else max_groups,
            overfetch_factor=(
                self.overfetch_factor if overfetch_factor is None else overfetch_factor
            ),
            exact_threshold=(
                self.exact_threshold if exact_threshold is None else exact_threshold
            ),
        )

    def multi_backend(
        self,
        *,
        version_to_generation: dict[str, str],
        encoder_profile_id: str,
        max_groups: int | None = None,
        overfetch_factor: int | None = None,
        exact_threshold: int | None = None,
    ) -> MultiGenerationQdrantDenseBackend:
        return MultiGenerationQdrantDenseBackend(
            self.client,
            version_to_generation=version_to_generation,
            encoder_profile_id=encoder_profile_id,
            corpus_index=self,
            max_groups=self.max_groups if max_groups is None else max_groups,
            overfetch_factor=(
                self.overfetch_factor if overfetch_factor is None else overfetch_factor
            ),
            exact_threshold=(
                self.exact_threshold if exact_threshold is None else exact_threshold
            ),
        )
