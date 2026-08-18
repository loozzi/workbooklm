# /src/rag/retrieval/vector_store.py

from qdrant_client import AsyncQdrantClient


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
