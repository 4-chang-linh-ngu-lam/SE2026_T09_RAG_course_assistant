"""Derived Qdrant collections and a dense backend for the existing retriever."""

from __future__ import annotations

import uuid
from pathlib import Path

from qdrant_client.http import models

from .embedding_store import load_generation, profile_id
from .rag_corpus import load_index_bundle

_POINT_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "lumi:qdrant:point:v1")


def collection_name(generation_id: uuid.UUID | str) -> str:
    return f"lumi_{uuid.UUID(str(generation_id)).hex}"


def _point_id(generation_id: uuid.UUID | str, chunk_id: str) -> str:
    return str(uuid.uuid5(_POINT_NAMESPACE, f"{generation_id}:{chunk_id}"))


class QdrantDenseBackend:
    def __init__(
        self,
        client,
        *,
        collection: str,
        generation_id: uuid.UUID | str,
        encoder_profile_id: str,
    ):
        self.client = client
        self.collection = collection
        self.identity = {
            "type": "qdrant",
            "collection": collection,
            "generation_id": str(generation_id),
            "encoder_profile_id": encoder_profile_id,
        }

    def search(
        self, query_vector, *, document_version_ids: list[str], limit: int
    ) -> list[tuple[str, float]]:
        if not document_version_ids:
            return []
        response = self.client.query_points(
            collection_name=self.collection,
            query=query_vector.tolist(),
            query_filter=models.Filter(
                must=[
                    models.FieldCondition(
                        key="document_version_id",
                        match=models.MatchAny(any=document_version_ids),
                    )
                ]
            ),
            limit=limit,
            with_payload=True,
            with_vectors=False,
        )
        return [
            (point.payload["chunk_id"], float(point.score)) for point in response.points
        ]


class MultiGenerationQdrantDenseBackend:
    """Dense backend that routes authorized document_version_ids to their Qdrant collections."""

    def __init__(
        self,
        client,
        *,
        version_to_generation: dict[str, str],
        encoder_profile_id: str,
    ):
        self.client = client
        self.version_to_collection = {
            str(vid): collection_name(gid)
            for vid, gid in version_to_generation.items()
        }
        self.identity = {
            "type": "qdrant_multi",
            "collections": sorted(set(self.version_to_collection.values())),
            "encoder_profile_id": encoder_profile_id,
        }

    def search(
        self, query_vector, *, document_version_ids: list[str], limit: int
    ) -> list[tuple[str, float]]:
        if not document_version_ids or limit <= 0:
            return []
        by_collection: dict[str, list[str]] = {}
        for vid in document_version_ids:
            col = self.version_to_collection.get(str(vid))
            if col:
                by_collection.setdefault(col, []).append(str(vid))
        if not by_collection:
            return []
        vector = query_vector.tolist()
        scored: dict[str, float] = {}
        for col, vids in by_collection.items():
            response = self.client.query_points(
                collection_name=col,
                query=vector,
                query_filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="document_version_id",
                            match=models.MatchAny(any=vids),
                        )
                    ]
                ),
                limit=limit,
                with_payload=True,
                with_vectors=False,
            )
            for point in response.points:
                cid = point.payload["chunk_id"]
                score = float(point.score)
                if cid not in scored or score > scored[cid]:
                    scored[cid] = score
        ranked = sorted(scored.items(), key=lambda item: (-item[1], item[0]))
        return ranked[:limit]


class QdrantCorpusIndex:
    def __init__(self, client):
        self.client = client

    def upload(self, directory: str | Path, *, generation_id: uuid.UUID | str) -> dict:
        loaded = load_index_bundle(directory)
        rows, vectors, profile, _ = load_generation(loaded["generation_dir"])
        generation_id = uuid.UUID(str(generation_id))
        collection = collection_name(generation_id)
        dimension = vectors.shape[1]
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
            raise ValueError("Qdrant collection vector contract differs from corpus")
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
        count = self.client.count(
            collection_name=collection,
            count_filter=models.Filter(
                must=[
                    models.FieldCondition(
                        key="document_version_id",
                        match=models.MatchValue(value=document_version_id),
                    )
                ]
            ),
            exact=True,
        ).count
        if count != len(rows):
            raise ValueError("Qdrant point count differs from corpus rows")
        return {
            "collection": collection,
            "generation_id": str(generation_id),
            "document_version_id": document_version_id,
            "points": count,
            "profile_id": profile_id(profile),
        }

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

    def backend(
        self, *, generation_id: uuid.UUID | str, encoder_profile_id: str
    ) -> QdrantDenseBackend:
        generation_id = uuid.UUID(str(generation_id))
        return QdrantDenseBackend(
            self.client,
            collection=collection_name(generation_id),
            generation_id=generation_id,
            encoder_profile_id=encoder_profile_id,
        )

    def multi_backend(
        self, *, version_to_generation: dict[str, str], encoder_profile_id: str
    ) -> MultiGenerationQdrantDenseBackend:
        return MultiGenerationQdrantDenseBackend(
            self.client,
            version_to_generation=version_to_generation,
            encoder_profile_id=encoder_profile_id,
        )
