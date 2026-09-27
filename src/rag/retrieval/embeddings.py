# /src/rag/retrieval/embeddings.py

import hashlib
import re

from langchain.embeddings import Embeddings
from langchain_ollama import OllamaEmbeddings
from langchain_openai import OpenAIEmbeddings

from rag.retrieval.cloudflare_embeddings import CloudflareWorkersAIEmbeddings

_NOT_SLUG = re.compile(r"[^a-z0-9]+")


def embedding_fingerprint(provider: str, model: str, dimension: int) -> str:
    """A short, collection-name-safe id for "vectors made by this embedder"."""
    raw = f"{provider}/{model}/{dimension}"
    slug = _NOT_SLUG.sub("_", f"{provider}_{model}".lower()).strip("_")[:40]
    digest = hashlib.sha256(raw.encode()).hexdigest()[:8]
    return f"{slug}_{dimension}_{digest}"


class EmbeddingService:
    """The embedding service is responsible for generating embeddings for text."""

    def __init__(
        self,
        provider: str,
        model: str,
        base_url: str | None = None,
        api_key: str | None = None,
        account_id: str | None = None,
        dimensions: int | None = None,
    ) -> None:
        self._provider = provider
        self._model = model
        self._base_url = base_url
        self._api_key = api_key
        self._account_id = account_id
        self._dimensions = dimensions
        self._embedder = self._select_embedder()

    def _select_embedder(self) -> Embeddings:
        """Select the appropriate embedder based on the configuration."""
        match self._provider:
            case "openai":
                return OpenAIEmbeddings(
                    model=self._model,
                    openai_api_key=self._api_key,
                    base_url=self._base_url,
                    dimensions=(
                        self._dimensions if self._model.startswith("text-embedding-3") else None
                    ),
                    check_embedding_ctx_length=self._base_url is None,
                )
            case "ollama":
                return OllamaEmbeddings(
                    model=self._model,
                    base_url=self._base_url,
                )
            case "cloudflare":
                if not (self._account_id and self._api_key):
                    raise ValueError("cloudflare embeddings need an account_id and an api_key")
                return CloudflareWorkersAIEmbeddings(
                    account_id=self._account_id,
                    api_token=self._api_key,
                    model=self._model,
                    **({"base_url": self._base_url} if self._base_url else {}),
                )
            case unknown:
                raise ValueError(f"No embedder for embedding_service {unknown!r}")

    async def aembed(self, text: str, dimension: int) -> list[float]:
        """Generate an embedding for the given text."""
        embedding = await self._embedder.aembed_query(text)
        if len(embedding) != dimension:
            raise ValueError(
                f"Embedding dimension mismatch: expected {dimension}, got {len(embedding)}"
            )
        return embedding

    async def abatch_embed(self, texts: list[str], dimension: int) -> list[list[float]]:
        """Generate embeddings for a batch of texts."""
        embeddings = await self._embedder.aembed_documents(texts)
        for embedding in embeddings:
            if len(embedding) != dimension:
                raise ValueError(
                    f"Embedding dimension mismatch: expected {dimension}, got {len(embedding)}"
                )
        return embeddings

    def embed(self, text: str, dimension: int) -> list[float]:
        """Generate an embedding for the given text."""
        embedding = self._embedder.embed_query(text)
        if len(embedding) != dimension:
            raise ValueError(
                f"Embedding dimension mismatch: expected {dimension}, got {len(embedding)}"
            )
        return embedding

    def batch_embed(self, texts: list[str], dimension: int) -> list[list[float]]:
        """Generate embeddings for a batch of texts."""
        embeddings = self._embedder.embed_documents(texts)
        for embedding in embeddings:
            if len(embedding) != dimension:
                raise ValueError(
                    f"Embedding dimension mismatch: expected {dimension}, got {len(embedding)}"
                )
        return embeddings
