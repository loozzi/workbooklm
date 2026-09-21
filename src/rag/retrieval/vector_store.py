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

# Every search filters on these (see `search`), so each gets a payload index. An
# unindexed filter is still correct, only slower — which is why it has to be said here.
PAYLOAD_INDEXED_FIELDS = ("notebook_id", "source_id")


class VectorStore:
    """Qdrant client with an explicit lifecycle.

    Takes loose parameters rather than Settings: `rag/` never imports `config`, so
    the eval harness and the CLI can build a VectorStore from a URL alone. Reading
    settings and passing them in belongs to api/dependencies.py.
    """

    def __init__(
        self,
        url: str,
        api_key: str | None = None,
        collection_prefix: str = "notebook_",
    ) -> None:
        self._url = url
        self._api_key = api_key
        self.collection_prefix = collection_prefix
        self._client: AsyncQdrantClient | None = None

    async def connect(self) -> None:
        """Build the client. Calling it again is a no-op.

        qdrant-client does hit the network from its constructor to compare client and
        server versions, but it only warns instead of raising when the server stays
        silent. So a successful connect() is no proof that Qdrant is alive — that is
        what ping() is for.
        """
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
        """A notebook's collection name (§4.2: one collection per notebook)."""
        return f"{self.collection_prefix}{str(notebook_id).replace('-', '_')}"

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
        """Create a notebook's collection if it doesn't exist yet, and its payload indexes.

        The indexes are ensured on every call, not only on creation: a collection made
        before they existed would otherwise never get them, and a filtered search
        without an index still returns the right points — it just scans for them, which
        is the kind of regression nobody sees until a notebook is large.
        `create_payload_index` on a field that already has the same index is a no-op
        on the server, so the extra round trip per ingest is the whole cost.

        Args:
            notebook_id (object): The notebook's ID.
            dense_size (int): The size of the dense vector for this notebook.
        """
        collection_name = self.collection_name(notebook_id)
        await self.connect()
        if not await self.client.collection_exists(collection_name=collection_name):
            await self.client.create_collection(
                collection_name=collection_name,
                vectors_config={
                    "dense": VectorParams(size=dense_size, distance=Distance.COSINE),
                },
                sparse_vectors_config={
                    "sparse": SparseVectorParams(modifier=Modifier.IDF),
                },
            )

        # `UUID` rather than `KEYWORD`: both fields only ever hold UUIDs, and the UUID
        # index stores them as 128-bit values instead of 36-byte strings (Qdrant ≥ 1.11).
        for field_name in PAYLOAD_INDEXED_FIELDS:
            await self.client.create_payload_index(
                collection_name=collection_name,
                field_name=field_name,
                field_schema=PayloadSchemaType.UUID,
            )

    async def upsert_chunks(
        self,
        notebook_id: object,
        chunks: list[Chunk],
        vectors: list[list[float]],
        sparse_vectors: list[SparseVector] | None = None,
    ) -> None:
        """Upsert chunks into a notebook's collection, dense and sparse in one write.

        Args:
            notebook_id (object): The notebook's ID.
            chunks (list[Chunk]): The chunks to upsert.
            vectors (list[list[float]]): The dense vectors for the chunks.
            sparse_vectors (list[SparseVector] | None): The BM25 term-frequency
                vectors, one per chunk. `None` writes dense-only points, which is a
                legitimate state and not an oversight — `dense_enabled=True,
                sparse_enabled=False` is a real ablation config.
        """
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
        """Delete a source's points whose `chunk_index` is at least `from_index`.

        `from_index=0` removes the whole source. `IngestionService.ingest` passes the
        new chunk count after upserting, which removes exactly what the upsert could
        not overwrite: point IDs are `uuid5(source_id:chunk_index)` (D4), so a
        re-ingest producing M chunks where there were N > M overwrites 0..M-1 and
        leaves M..N-1 behind — no error, just a search that returns two chunkers'
        output side by side.

        Filtered by `_scope_filter`, the same notebook + source condition every search
        uses, so a delete cannot reach past the notebook any more than a read can.
        A missing collection is a no-op: nothing to delete is not a failure.
        """
        collection_name = self.collection_name(notebook_id)
        await self.connect()
        if not await self.client.collection_exists(collection_name=collection_name):
            return

        scope = self._scope_filter(notebook_id, [source_id])
        if from_index > 0:
            scope.must.append(  # type: ignore[union-attr]  # _scope_filter builds a list
                models.FieldCondition(key="chunk_index", range=models.Range(gte=from_index))
            )
        await self.client.delete(
            collection_name=collection_name,
            points_selector=models.FilterSelector(filter=scope),
            # Waited on so a caller that counts or searches next sees the result, the
            # same guarantee `upsert` gives by default.
            wait=True,
        )

    async def delete_notebook(self, notebook_id: object) -> None:
        """Drop a notebook's whole collection.

        A notebook owns its collection (D7), so its delete is a drop rather than a
        filtered point delete: there is nothing in it to keep, and dropping leaves no
        room for a filter bug to strand points the way a `delete(filter=...)` over a
        mis-stamped payload would. That is half the reason D7 chose per-notebook
        collections in the first place.

        A missing collection is a no-op: a notebook whose sources never finished
        ingesting has none, and refusing to delete it would leave the row behind.
        """
        collection_name = self.collection_name(notebook_id)
        await self.connect()
        if not await self.client.collection_exists(collection_name=collection_name):
            return
        await self.client.delete_collection(collection_name=collection_name)

    async def get_chunks(
        self,
        notebook_id: object,
        chunk_ids: Sequence[uuid.UUID],
    ) -> list[Chunk]:
        """The stored chunks behind these point IDs, in the order they were asked for.

        What a citation card shows: a citation carries point IDs (`Citation.
        source_chunk_ids`), and the chunk text lives only here. A `scroll` with the
        notebook scope *and* the IDs in one Qdrant filter rather than `retrieve(ids)`:
        `retrieve` takes no filter, and enforced constraint 8 is that nothing read
        from Qdrant is scoped in Python afterwards. So a point ID from another notebook
        — or a foreign point inside this collection — matches nothing.

        An ID with no point (its source was deleted, or re-ingested into fewer
        chunks, D32) is simply absent from the result. A notebook with no collection
        yet has no chunks, which is an empty answer rather than an error.
        """
        if not chunk_ids:
            return []
        collection_name = self.collection_name(notebook_id)
        await self.connect()
        if not await self.client.collection_exists(collection_name=collection_name):
            return []

        scope = self._scope_filter(notebook_id, None)
        scope.must.append(  # type: ignore[union-attr]  # _scope_filter builds a list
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

    @staticmethod
    def _payload(notebook_id: object, chunk: Chunk) -> dict[str, object]:
        """The chunk as stored, stamped with the notebook it belongs to.

        The collection already scopes a point to one notebook (D7); the stamp is what
        lets every search *also* filter on it inside Qdrant, so a bug that resolves the
        wrong collection returns nothing instead of another notebook's chunks.

        Stamped here rather than added to `Chunk`: a chunker has no notebook to put
        there, and `VectorStore` is already handed `notebook_id` on every write. It is
        not part of the point ID either (D4), so re-ingesting a source still overwrites
        its points in place. `_to_scored_chunks` validates the payload back into a
        `Chunk`, which ignores the extra key.
        """
        return {**chunk.model_dump(mode="json"), "notebook_id": str(notebook_id)}

    @staticmethod
    def _named_vectors(
        vector: list[float],
        sparse_vector: SparseVector | None,
    ) -> dict[str, object]:
        """Map our vector types onto Qdrant's, the one place that translation happens.

        A chunk that encodes to nothing — all stopwords, or only digits and symbols —
        gets no `sparse` entry at all rather than an empty one. Qdrant accepts an
        empty sparse vector, so this is a decision rather than a constraint: an
        absent vector says "this chunk has no indexable terms", while an empty one
        stores a vector that can never match and reads later as a bug in the encoder.
        Either way the point stays fully retrievable by dense search.
        """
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
        """Search a notebook's collection: dense, sparse, or both fused with RRF.

        Scoped inside Qdrant, never in Python. Every leg — each prefetch as well as the
        final query — carries a filter on `notebook_id` and, when given, `source_ids`.
        Filtering the results afterwards would break top-k silently: ask for 10, keep
        the 3 that belong to the selected sources, and nothing downstream can tell a
        thin answer from a thin notebook. Filtering in the engine means `limit` counts
        only points that were allowed to match in the first place.

        For RRF the filter goes on each `Prefetch` *and* on the outer query. What must
        not happen is a prefetch that runs unfiltered: it would spend its
        `limit * LIMIT_FACTOR` candidates on other sources, and RRF would fuse what
        little was left. Qdrant 1.12 does propagate the outer filter into prefetches,
        and either placement alone passes `tests/integration/test_notebook_scoping.py`
        (only removing both fails it) — but that propagation is server behaviour this
        code would otherwise depend on silently, so each prefetch states its own.

        Which legs run is decided by which vectors arrive, not by a flag — the caller
        already made that decision when it chose to encode a query or not, and a
        second switch here could disagree with it. `RetrievalPipeline` maps
        `RetrievalConfig.dense_enabled` / `sparse_enabled` onto these two arguments.

        Fusion happens inside Qdrant (`FusionQuery`), not in Python. Two prefetches
        over `limit * LIMIT_FACTOR` candidates each give RRF something to fuse: fusing
        two lists already truncated to `limit` would mostly re-rank the same points
        both legs agreed on and throw away exactly the ones only one leg found, which
        is the entire reason for running two legs.

        Args:
            notebook_id (object): The notebook's ID.
            query_vector (list[float] | None): The dense vector to search with. `None`
                runs sparse-only, which is a real ablation config (`evaluation.md`
                §8.1) and the one this leg is measured on before any fusion.
            query_sparse_vector (SparseVector | None): The BM25 term-frequency vector
                to search with. `None` searches dense-only, which is a legitimate state
                and not an oversight — `dense_enabled=True, sparse_enabled=False` is a
                real ablation config.
            limit (int): The maximum number of results to return.
            source_ids (Sequence[uuid.UUID] | None): Restrict the search to these
                sources. `None` searches every source in the notebook. An empty
                sequence selects no source, so it returns `[]` without a query —
                treating it as "no restriction" would turn an empty selection in
                the UI into the widest possible search.

        Returns:
            list[ScoredChunk]: The chunks that matched, ordered by score, each tagged
                with the leg that produced it. The score is Qdrant's — cosine for
                dense, BM25 for sparse, an RRF score when fused — so it is comparable
                within one call and meaningless across two of different kinds.

        Raises:
            ValueError: If neither vector is given. That is a caller bug, and the
                alternative (returning an empty list) would read downstream as "the
                collection had nothing", which is a different and much harder bug.
        """
        if query_vector is None and query_sparse_vector is None:
            raise ValueError("search needs a dense vector, a sparse vector, or both")

        # An all-stopword query encodes to nothing. That is not a caller bug — it is a
        # real query that BM25 has no term to match — so the sparse leg is simply
        # dropped rather than sent to Qdrant as an empty vector.
        sparse = None if (query_sparse_vector is None or query_sparse_vector.is_empty) \
            else query_sparse_vector
        if query_vector is None and sparse is None:
            # Sparse-only, and the query had no indexable term. Nothing can match, and
            # an empty result is the honest answer rather than an error.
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
            # Redundant with the prefetch filters, deliberately: see the docstring.
            query_filter=query_filter,
            limit=limit,
            with_payload=True,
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
        )
        return self._to_scored_chunks(response, source)

    @staticmethod
    def _scope_filter(
        notebook_id: object,
        source_ids: Sequence[uuid.UUID] | None,
    ) -> models.Filter:
        """The filter every leg of `search` carries, built in exactly one place.

        `notebook_id` is always a `must`, even though the collection is already the
        notebook's (D7): the collection name is derived from a caller's argument, and
        if that derivation ever resolves the wrong collection, this condition turns a
        cross-notebook leak into an empty result. It matches the stamp `_payload`
        writes, so the two must stay the same string form.
        """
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
        """Qdrant points back into `rag/` types, the one place that translation happens.

        `Chunk.model_validate(point.payload)` rather than field-by-field construction:
        the payload was written with `chunk.model_dump(mode="json")`, so the round trip
        stays correct the day a field is added to `Chunk`.

        The score is carried, not dropped. A reranker takes `ScoredChunk`, and a caller
        that fuses two calls has nothing to fuse on without it.
        """
        return [
            ScoredChunk(
                chunk=Chunk.model_validate(point.payload),
                score=point.score,
                source=source,
            )
            for point in response.points
        ]
