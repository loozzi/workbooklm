# /src/rag/retrieval/vector_store.py

import uuid
from collections.abc import Sequence
from typing import Literal

from qdrant_client import AsyncQdrantClient, models
from qdrant_client.models import (
    Distance,
    Modifier,
    PayloadSchemaType,
    PointStruct,
    SparseVectorParams,
    VectorParams,
)
from qdrant_client.models import SparseVector as QdrantSparseVector

from rag.schemas import Chunk, ScoredChunk, SparseVector

LIMIT_FACTOR = 3

DENSE_VECTOR = "dense"

PAYLOAD_INDEXED_FIELDS = ("notebook_id", "source_id")


class VectorStore:
    """Qdrant client with an explicit lifecycle."""

    def __init__(
        self,
        url: str,
        api_key: str | None = None,
        collection_prefix: str = "notebook_",
        embedding_tag: str | None = None,
    ) -> None:
        self._url = url
        self._api_key = api_key
        self.collection_prefix = collection_prefix
        self.embedding_tag = embedding_tag
        self._client: AsyncQdrantClient | None = None

    async def connect(self) -> None:
        """Build the client. Calling it again is a no-op."""
        if self._client is not None:
            return
        self._client = AsyncQdrantClient(url=self._url, api_key=self._api_key)

    async def close(self) -> None:
        if self._client is None:
            return
        await self._client.close()
        self._client = None

    @property
    def client(self) -> AsyncQdrantClient:
        if self._client is None:
            raise RuntimeError("VectorStore.connect() must be awaited before using client")
        return self._client

    def collection_name(self, notebook_id: object) -> str:
        """A notebook's collection for the current embedding (§4.2, D7)."""
        base = self._notebook_base(notebook_id)
        return f"{base}__{self.embedding_tag}" if self.embedding_tag else base

    def _notebook_base(self, notebook_id: object) -> str:
        return f"{self.collection_prefix}{str(notebook_id).replace('-', '_')}"

    async def _notebook_collections(self, notebook_id: object) -> list[str]:
        """Every collection holding this notebook's points, under any embedding."""
        base = self._notebook_base(notebook_id)
        response = await self.client.get_collections()
        return [
            collection.name
            for collection in response.collections
            if collection.name == base or collection.name.startswith(f"{base}__")
        ]

    async def ping(self) -> bool:
        """True if Qdrant answers. Swallows errors because this is a health check."""
        client = self.client
        try:
            await client.get_collections()
        except Exception:
            return False
        return True

    async def __aenter__(self) -> "VectorStore":
        await self.connect()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    async def ensure_collection(self, notebook_id: object, dense_size: int) -> None:
        """Create a notebook's collection if it doesn't exist yet, and its payload indexes."""
        collection_name = self.collection_name(notebook_id)
        await self.connect()
        if await self.client.collection_exists(collection_name=collection_name):
            await self._check_dense_size(collection_name, dense_size)
        else:
            await self.client.create_collection(
                collection_name=collection_name,
                vectors_config={
                    "dense": VectorParams(size=dense_size, distance=Distance.COSINE),
                },
                sparse_vectors_config={
                    "sparse": SparseVectorParams(modifier=Modifier.IDF),
                },
            )

        for field_name in PAYLOAD_INDEXED_FIELDS:
            await self.client.create_payload_index(
                collection_name=collection_name,
                field_name=field_name,
                field_schema=PayloadSchemaType.UUID,
            )

    async def _check_dense_size(self, collection_name: str, dense_size: int) -> None:
        """Refuse to write into a collection built for another vector width."""
        info = await self.client.get_collection(collection_name=collection_name)
        vectors = info.config.params.vectors
        existing = vectors.get("dense") if isinstance(vectors, dict) else vectors
        if existing is not None and existing.size != dense_size:
            raise ValueError(
                f"collection {collection_name!r} holds {existing.size}-d vectors but the "
                f"embedder produces {dense_size}-d; re-ingest into a fresh collection "
                "instead of mixing widths"
            )

    async def upsert_chunks(
        self,
        notebook_id: object,
        chunks: list[Chunk],
        vectors: list[list[float]],
        sparse_vectors: list[SparseVector] | None = None,
    ) -> None:
        """Upsert chunks into a notebook's collection, dense and sparse in one write."""
        collection_name = self.collection_name(notebook_id)

        await self.connect()

        sparse = sparse_vectors if sparse_vectors is not None else [None] * len(chunks)
        points = [
            PointStruct(
                id=str(chunk.point_id),
                vector=self._named_vectors(vector, sparse_vector),
                payload=self._payload(notebook_id, chunk),
            )
            for chunk, vector, sparse_vector in zip(chunks, vectors, sparse, strict=True)
        ]
        await self.client.upsert(
            collection_name=collection_name,
            points=points,
        )

    async def delete_source(
        self,
        notebook_id: object,
        source_id: uuid.UUID,
        *,
        from_index: int = 0,
    ) -> None:
        """Delete a source's points whose `chunk_index` is at least `from_index`."""
        await self.connect()
        if from_index > 0:
            collection_names = [self.collection_name(notebook_id)]
        else:
            collection_names = await self._notebook_collections(notebook_id)

        scope = self._scope_filter(notebook_id, [source_id])
        if from_index > 0:
            scope.must.append(  # type: ignore[union-attr]
                models.FieldCondition(key="chunk_index", range=models.Range(gte=from_index))
            )
        for collection_name in collection_names:
            if not await self.client.collection_exists(collection_name=collection_name):
                continue
            await self.client.delete(
                collection_name=collection_name,
                points_selector=models.FilterSelector(filter=scope),
                wait=True,
            )

    async def delete_notebook(self, notebook_id: object) -> None:
        """Drop a notebook's whole collection."""
        await self.connect()
        for collection_name in await self._notebook_collections(notebook_id):
            await self.client.delete_collection(collection_name=collection_name)

    async def get_chunks(
        self,
        notebook_id: object,
        chunk_ids: Sequence[uuid.UUID],
    ) -> list[Chunk]:
        """The stored chunks behind these point IDs, in the order they were asked for."""
        if not chunk_ids:
            return []
        collection_name = self.collection_name(notebook_id)
        await self.connect()
        if not await self.client.collection_exists(collection_name=collection_name):
            return []

        scope = self._scope_filter(notebook_id, None)
        scope.must.append(  # type: ignore[union-attr]
            models.HasIdCondition(has_id=[str(chunk_id) for chunk_id in chunk_ids])
        )
        points, _next = await self.client.scroll(
            collection_name=collection_name,
            scroll_filter=scope,
            limit=len(chunk_ids),
            with_payload=True,
            with_vectors=False,
        )
        found = {str(point.id): Chunk.model_validate(point.payload) for point in points}
        return [found[str(chunk_id)] for chunk_id in chunk_ids if str(chunk_id) in found]

    async def sample_chunks(
        self,
        notebook_id: object,
        source_ids: Sequence[uuid.UUID],
        *,
        per_source: int,
    ) -> list[Chunk]:
        """The first `per_source` chunks of each source, in source order."""
        if not source_ids or per_source <= 0:
            return []
        collection_name = self.collection_name(notebook_id)
        await self.connect()
        if not await self.client.collection_exists(collection_name=collection_name):
            return []

        scope = self._scope_filter(notebook_id, source_ids)
        scope.must.append(  # type: ignore[union-attr]
            models.FieldCondition(key="chunk_index", range=models.Range(lt=per_source))
        )
        points, _next = await self.client.scroll(
            collection_name=collection_name,
            scroll_filter=scope,
            limit=per_source * len(source_ids),
            with_payload=True,
            with_vectors=False,
        )
        chunks = [Chunk.model_validate(point.payload) for point in points]
        order = {source_id: position for position, source_id in enumerate(source_ids)}
        return sorted(chunks, key=lambda chunk: (order.get(chunk.source_id, 0), chunk.chunk_index))

    @staticmethod
    def _payload(notebook_id: object, chunk: Chunk) -> dict[str, object]:
        """The chunk as stored, stamped with the notebook it belongs to."""
        return {**chunk.model_dump(mode="json"), "notebook_id": str(notebook_id)}

    @staticmethod
    def _named_vectors(
        vector: list[float],
        sparse_vector: SparseVector | None,
    ) -> dict[str, object]:
        """Map our vector types onto Qdrant's, the one place that translation happens."""
        named: dict[str, object] = {"dense": vector}
        if sparse_vector is not None and not sparse_vector.is_empty:
            named["sparse"] = QdrantSparseVector(
                indices=sparse_vector.indices,
                values=sparse_vector.values,
            )
        return named

    async def search(
        self,
        notebook_id: object,
        query_vector: list[float] | None = None,
        query_sparse_vector: SparseVector | None = None,
        limit: int = 10,
        source_ids: Sequence[uuid.UUID] | None = None,
    ) -> list[ScoredChunk]:
        """Search a notebook's collection: dense, sparse, or both fused with RRF."""
        if query_vector is None and query_sparse_vector is None:
            raise ValueError("search needs a dense vector, a sparse vector, or both")

        sparse = None if (query_sparse_vector is None or query_sparse_vector.is_empty) \
            else query_sparse_vector
        if query_vector is None and sparse is None:
            return []

        if source_ids is not None and not source_ids:
            return []

        collection_name = self.collection_name(notebook_id)
        query_filter = self._scope_filter(notebook_id, source_ids)

        await self.connect()

        if sparse is None:
            return await self._query(
                collection_name, query_vector, "dense", limit, "dense", query_filter
            )

        if query_vector is None:
            sparse_query = QdrantSparseVector(indices=sparse.indices, values=sparse.values)
            return await self._query(
                collection_name, sparse_query, "sparse", limit, "sparse", query_filter
            )

        response = await self.client.query_points(
            collection_name=collection_name,
            prefetch=[
                models.Prefetch(
                    query=query_vector,
                    using="dense",
                    filter=query_filter,
                    limit=limit * LIMIT_FACTOR,
                ),
                models.Prefetch(
                    query=QdrantSparseVector(
                        indices=sparse.indices,
                        values=sparse.values,
                    ),
                    using="sparse",
                    filter=query_filter,
                    limit=limit * LIMIT_FACTOR,
                ),
            ],
            query=models.FusionQuery(fusion=models.Fusion.RRF),
            query_filter=query_filter,
            limit=limit,
            with_payload=True,
            with_vectors=[DENSE_VECTOR],
        )

        return self._to_scored_chunks(response, "rrf")

    async def _query(
        self,
        collection_name: str,
        query: object,
        using: str,
        limit: int,
        source: Literal["dense", "sparse"],
        query_filter: models.Filter,
    ) -> list[ScoredChunk]:
        """One single-leg query. `using` names the slot; omitting it queries the wrong one."""
        response = await self.client.query_points(
            collection_name=collection_name,
            query=query,
            using=using,
            query_filter=query_filter,
            limit=limit,
            with_payload=True,
            with_vectors=[DENSE_VECTOR],
        )
        return self._to_scored_chunks(response, source)

    @staticmethod
    def _scope_filter(
        notebook_id: object,
        source_ids: Sequence[uuid.UUID] | None,
    ) -> models.Filter:
        """The filter every leg of `search` carries, built in exactly one place."""
        conditions: list[models.Condition] = [
            models.FieldCondition(
                key="notebook_id",
                match=models.MatchValue(value=str(notebook_id)),
            )
        ]
        if source_ids is not None:
            conditions.append(
                models.FieldCondition(
                    key="source_id",
                    match=models.MatchAny(any=[str(source_id) for source_id in source_ids]),
                )
            )
        return models.Filter(must=conditions)

    @staticmethod
    def _to_scored_chunks(
        response: object,
        source: Literal["dense", "sparse", "rrf"],
    ) -> list[ScoredChunk]:
        """Qdrant points back into `rag/` types, the one place that translation happens."""
        return [
            ScoredChunk(
                chunk=Chunk.model_validate(point.payload),
                score=point.score,
                source=source,
                dense_vector=VectorStore._dense_vector(point),
            )
            for point in response.points
        ]

    @staticmethod
    def _dense_vector(point: object) -> list[float] | None:
        """The point's dense vector, or None when it was not returned."""
        vectors = getattr(point, "vector", None)
        if isinstance(vectors, dict):
            dense = vectors.get(DENSE_VECTOR)
            return list(dense) if isinstance(dense, list) else None
        return None
