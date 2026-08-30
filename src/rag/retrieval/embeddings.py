# /src/rag/retrieval/embeddings.py

from langchain.embeddings import Embeddings
from langchain_ollama import OllamaEmbeddings
from langchain_openai import OpenAIEmbeddings


class EmbeddingService:
    """The embedding service is responsible for generating embeddings for text.

    It handles the entire embedding process, including generating embeddings and
    storing them in the vector store.

    Takes loose parameters rather than Settings: `rag/` never imports `config`, so
    eval/ and a CLI backfill can build one without a Settings instance. Reading
    settings and passing them in belongs to the worker.
    """

    def __init__(
        self,
        provider: str,
        model: str,
        base_url: str | None = None,
        api_key: str | None = None,
    ) -> None:
        self._provider = provider
        self._model = model
        self._base_url = base_url
        self._api_key = api_key
        self._embedder = self._select_embedder()

    def _select_embedder(self) -> Embeddings:
        """Select the appropriate embedder based on the configuration."""
        match self._provider:
            case "openai":
                return OpenAIEmbeddings(
                    model=self._model,
                    openai_api_key=self._api_key,
                )
            case "ollama":
                return OllamaEmbeddings(
                    model=self._model,
                    base_url=self._base_url,
                )
            case unknown:
                raise ValueError(f"No embedder for embedding_service {unknown!r}")

    async def aembed(self, text: str, dimension: int) -> list[float]:
        """Generate an embedding for the given text.

        Args:
            text (str): The text to generate an embedding for.
            dimension (int): The dimension of the embedding.
        """
        embedding = await self._embedder.aembed_query(text)
        if len(embedding) != dimension:
            raise ValueError(
                f"Embedding dimension mismatch: expected {dimension}, got {len(embedding)}"
            )
        return embedding

    async def abatch_embed(self, texts: list[str], dimension: int) -> list[list[float]]:
        """Generate embeddings for a batch of texts.

        Args:
            texts (list[str]): The texts to generate embeddings for.
            dimension (int): The dimension of the embeddings.
        """
        embeddings = await self._embedder.aembed_documents(texts)
        for embedding in embeddings:
            if len(embedding) != dimension:
                raise ValueError(
                    f"Embedding dimension mismatch: expected {dimension}, got {len(embedding)}"
                )
        return embeddings

    def embed(self, text: str, dimension: int) -> list[float]:
        """Generate an embedding for the given text.

        Args:
            text (str): The text to generate an embedding for.
            dimension (int): The dimension of the embedding.
        """
        embedding = self._embedder.embed_query(text)
        if len(embedding) != dimension:
            raise ValueError(
                f"Embedding dimension mismatch: expected {dimension}, got {len(embedding)}"
            )
        return embedding

    def batch_embed(self, texts: list[str], dimension: int) -> list[list[float]]:
        """Generate embeddings for a batch of texts.

        Args:
            texts (list[str]): The texts to generate embeddings for.
            dimension (int): The dimension of the embeddings.
        """
        embeddings = self._embedder.embed_documents(texts)
        for embedding in embeddings:
            if len(embedding) != dimension:
                raise ValueError(
                    f"Embedding dimension mismatch: expected {dimension}, got {len(embedding)}"
                )
        return embeddings
