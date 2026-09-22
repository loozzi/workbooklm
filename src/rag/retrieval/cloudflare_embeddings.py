# /src/rag/retrieval/cloudflare_embeddings.py
"""Cloudflare Workers AI as a LangChain `Embeddings`, over plain httpx.

Written here rather than taken from `langchain-cloudflare` or through Cloudflare's
OpenAI-compatible endpoint with `OpenAIEmbeddings`:

- The package would be a dependency for ~100 lines of HTTP, and it hides the two
  things that matter for ingest — batch size and what happens on a 429.
- `OpenAIEmbeddings` tokenizes with tiktoken and sends token ids unless told not
  to, which only OpenAI itself accepts; and it retries on its own schedule.

The REST contract (`/accounts/{id}/ai/run/{model}`, body `{"text": [...]}`, reply
`{"result": {"shape": [n, d], "data": [[...]]}, "success": true}`) is the "Input
Embedding" variant of the model schema. Only dense vectors come back: bge-m3's
sparse and multi-vector outputs are not exposed by Workers AI, which is why the
sparse leg stays on local BM25 (`SparseEncoder`) whichever dense provider is live.
"""

import asyncio
import time
from collections.abc import Iterator

import httpx
from langchain_core.embeddings import Embeddings

# The schema's `maxItems` for a text batch. Larger batches are a 400, not a slowdown.
MAX_BATCH_SIZE = 100

# 429 is Workers AI's rate limit; 5xx and transport errors are its capacity blips.
# Anything else in 4xx is a bad request or bad credentials — retrying cannot help.
RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


class CloudflareEmbeddingError(RuntimeError):
    """Workers AI refused a request, or kept failing past the retry budget."""


class CloudflareWorkersAIEmbeddings(Embeddings):
    def __init__(
        self,
        *,
        account_id: str,
        api_token: str,
        model: str = "@cf/baai/bge-m3",
        base_url: str = "https://api.cloudflare.com/client/v4",
        batch_size: int = MAX_BATCH_SIZE,
        max_retries: int = 4,
        timeout_seconds: float = 60.0,
        # True so an over-long input is cut to the model's window rather than failing
        # the whole ingest. Chunks are ~512 tokens against a 60k window, so in practice
        # this only ever touches a pathological query.
        truncate_inputs: bool = True,
        # Tests pass an `httpx.MockTransport`, which serves both the sync and the
        # async client. Production leaves it None and gets httpx's real transport.
        transport: httpx.MockTransport | None = None,
    ) -> None:
        if not 1 <= batch_size <= MAX_BATCH_SIZE:
            raise ValueError(f"batch_size must be between 1 and {MAX_BATCH_SIZE}")
        self._url = f"{base_url.rstrip('/')}/accounts/{account_id}/ai/run/{model}"
        self._headers = {"Authorization": f"Bearer {api_token}"}
        self._batch_size = batch_size
        self._max_retries = max_retries
        self._timeout = timeout_seconds
        self._truncate = truncate_inputs
        self._transport = transport

    # ── LangChain surface ────────────────────────────────────────────────────

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        with httpx.Client(
            timeout=self._timeout, headers=self._headers, transport=self._transport
        ) as client:
            vectors: list[list[float]] = []
            for batch in self._batches(texts):
                vectors.extend(self._post_sync(client, batch))
            return vectors

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        # TODO(usage): the reply carries no token count, so billing these calls needs a
        # local estimate — see the TODO on `EmbeddingService`.
        async with httpx.AsyncClient(
            timeout=self._timeout, headers=self._headers, transport=self._transport
        ) as client:
            vectors: list[list[float]] = []
            # Sequential rather than gathered: concurrency here mostly buys 429s from
            # the per-account rate limit, and ingest is not latency-bound.
            for batch in self._batches(texts):
                vectors.extend(await self._post_async(client, batch))
            return vectors

    async def aembed_query(self, text: str) -> list[float]:
        return (await self.aembed_documents([text]))[0]

    # ── transport ────────────────────────────────────────────────────────────

    def _batches(self, texts: list[str]) -> Iterator[list[str]]:
        for start in range(0, len(texts), self._batch_size):
            yield texts[start : start + self._batch_size]

    def _body(self, batch: list[str]) -> dict[str, object]:
        return {"text": batch, "truncate_inputs": self._truncate}

    def _post_sync(self, client: httpx.Client, batch: list[str]) -> list[list[float]]:
        for attempt in range(self._max_retries + 1):
            try:
                response = client.post(self._url, json=self._body(batch))
            except httpx.TransportError as exc:
                if attempt == self._max_retries:
                    raise CloudflareEmbeddingError(f"Workers AI unreachable: {exc}") from exc
                time.sleep(self._backoff(attempt, None))
                continue
            if response.status_code in RETRYABLE_STATUS and attempt < self._max_retries:
                time.sleep(self._backoff(attempt, response))
                continue
            return self._parse(response, len(batch))
        raise AssertionError("unreachable")  # the last attempt always returns or raises

    async def _post_async(
        self, client: httpx.AsyncClient, batch: list[str]
    ) -> list[list[float]]:
        for attempt in range(self._max_retries + 1):
            try:
                response = await client.post(self._url, json=self._body(batch))
            except httpx.TransportError as exc:
                if attempt == self._max_retries:
                    raise CloudflareEmbeddingError(f"Workers AI unreachable: {exc}") from exc
                await asyncio.sleep(self._backoff(attempt, None))
                continue
            if response.status_code in RETRYABLE_STATUS and attempt < self._max_retries:
                await asyncio.sleep(self._backoff(attempt, response))
                continue
            return self._parse(response, len(batch))
        raise AssertionError("unreachable")

    @staticmethod
    def _backoff(attempt: int, response: httpx.Response | None) -> float:
        """Honour `Retry-After` when the server sends one, else 1s, 2s, 4s, ..."""
        if response is not None:
            retry_after = response.headers.get("retry-after", "")
            if retry_after.isdigit():
                return min(float(retry_after), 60.0)
        return float(2**attempt)

    @staticmethod
    def _parse(response: httpx.Response, expected: int) -> list[list[float]]:
        """The vectors, or an error naming what Cloudflare said.

        The count is checked because an envelope that parses but carries the wrong
        number of vectors would zip against the wrong chunks downstream — the same
        silent misalignment `upsert_chunks`'s `strict=True` exists to catch, caught
        here with a message that says where it came from.
        """
        try:
            body = response.json()
        except ValueError:
            body = None
        if response.status_code != 200 or not isinstance(body, dict) or not body.get("success"):
            errors = body.get("errors") if isinstance(body, dict) else response.text[:500]
            raise CloudflareEmbeddingError(
                f"Workers AI returned {response.status_code}: {errors}"
            )
        data = (body.get("result") or {}).get("data")
        if not isinstance(data, list) or len(data) != expected:
            got = len(data) if isinstance(data, list) else data
            raise CloudflareEmbeddingError(f"Workers AI returned {got} vectors for {expected}")
        return data
