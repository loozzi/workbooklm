# /src/rag/retrieval/vector_store.py

from qdrant_client import AsyncQdrantClient
from qdrant_client.models import (
    Distance,
    Modifier,
    PointStruct,
    SparseVectorParams,
    VectorParams,
)
from qdrant_client.models import (SparseVector as QdrantSparseVector)

from rag.schemas import Chunk, SparseVector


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
        """Create a notebook's collection if it doesn't exist yet.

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

            # TODO: indexing here
            # await self._client.create_payload_index(
            #     collection_name=collection_name,
            #     field_name="source_id",
            #     field_schema=PayloadFieldSchema(type="keyword"),
            # )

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
                payload=chunk.model_dump(mode="json"),
            )
            for chunk, vector, sparse_vector in zip(chunks, vectors, sparse, strict=True)
        ]
        await self.client.upsert(
            collection_name=collection_name,
            points=points,
        )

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
