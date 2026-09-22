# /src/rag/retrieval/embeddings.py

import hashlib
import re

from langchain.embeddings import Embeddings
from langchain_ollama import OllamaEmbeddings
from langchain_openai import OpenAIEmbeddings

from rag.retrieval.cloudflare_embeddings import CloudflareWorkersAIEmbeddings

_NOT_SLUG = re.compile(r"[^a-z0-9]+")


def embedding_fingerprint(provider: str, model: str, dimension: int) -> str:
    """A short, collection-name-safe id for "vectors made by this embedder".

    `VectorStore` appends it to every collection name, so each embedding gets its
    own collection per notebook. That is what makes switching model safe: vectors
    from two models live in unrelated spaces, and searching one with the other's
    query vector raises nothing when the widths happen to match (qwen3-embedding:0.6b
    and bge-m3 are both 1024) — it just returns wrong neighbours. With the
    fingerprint in the name, a switch lands on an empty collection instead, and
    switching back finds the old one intact.

    The readable slug is for a human listing collections; the hash is what keeps two
    models whose slugs collide (`a/b` vs `a-b`) apart. Provider is part of it
    deliberately: bge-m3 on Ollama and on Workers AI are not guaranteed to be
    identical vectors.
    """
    raw = f"{provider}/{model}/{dimension}"
    slug = _NOT_SLUG.sub("_", f"{provider}_{model}".lower()).strip("_")[:40]
    digest = hashlib.sha256(raw.encode()).hexdigest()[:8]
    return f"{slug}_{dimension}_{digest}"


class EmbeddingService:
    """The embedding service is responsible for generating embeddings for text.

    It handles the entire embedding process, including generating embeddings and
    storing them in the vector store.

    Takes loose parameters rather than Settings: `rag/` never imports `config`, so
    eval/ and a CLI backfill can build one without a Settings instance. Reading
    settings and passing them in belongs to the worker.

    Adding a provider is a branch in `_select_embedder`, an entry in
    `config.EmbeddingProvider`, and rows in `config.EMBEDDING_DIMENSIONS` — no call
    site changes, since every entry point maps `settings.embedding` the same way.

    TODO(usage): embedding calls are not recorded anywhere. Chat calls go through
    `services/llm/LLMClient`, which prices each one into a `UsageSink` (D27); an
    embedding call has no equivalent, so a paid provider (OpenAI, Workers AI) spends
    money the usage ledger never sees. Wanted: an optional `UsageSink` constructor
    argument, one record per `aembed`/`abatch_embed` with an input-token count
    (neither Ollama nor Workers AI returns one, so tokenize locally), and embedding
    rows in `services/llm/pricing.py`. Until then, a model missing from pricing is
    the honest state — see the "unpriced, not free" rule there.
    """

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
                    # Only the text-embedding-3 family can shorten its output
                    # (Matryoshka); ada-002 rejects the parameter outright.
                    dimensions=(
                        self._dimensions if self._model.startswith("text-embedding-3") else None
                    ),
                    # Off the OpenAI host, the default of sending tiktoken ids instead
                    # of text is a request nothing else understands.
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
