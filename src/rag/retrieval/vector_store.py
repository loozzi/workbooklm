# /src/rag/retrieval/vector_store.py

from qdrant_client import AsyncQdrantClient


class VectorStore:
    """Qdrant client với vòng đời tường minh.

    Nhận tham số rời chứ không nhận Settings: `rag/` không import `config`, nhờ vậy
    eval harness và CLI dựng được VectorStore chỉ với một URL. Việc đọc settings
    rồi truyền vào thuộc về api/dependencies.py.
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
        """Dựng client. Gọi lại lần nữa là no-op.

        qdrant-client có gọi mạng ngay trong constructor để so version client/server,
        nhưng chỉ cảnh báo chứ không raise khi server im lặng. Vậy nên connect() thành
        công vẫn chưa chứng minh Qdrant sống — đó là việc của ping().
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
            raise RuntimeError("VectorStore.connect() phải được await trước khi dùng client")
        return self._client

    def collection_name(self, notebook_id: object) -> str:
        """Tên collection của một notebook (§4.2: một collection cho mỗi notebook)."""
        return f"{self.collection_prefix}{str(notebook_id).replace('-', '_')}"

    async def ping(self) -> bool:
        """True nếu Qdrant trả lời được. Nuốt lỗi vì đây là health check."""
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
