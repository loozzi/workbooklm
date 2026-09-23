# /src/services/llm/embeddings.py
"""The embedding twin of `LLMClient`: every embedding call becomes one `LLMUsage`.

A wrapper, not a `UsageSink` argument on `EmbeddingService`: the service is built once
per process (API startup, worker startup) and shared by every concurrent answer and
job, while a sink is per-request state. A sink on the shared service would pour two
answers' calls into one bill. This is cheap to construct, so the entry point builds
one per answer or job around the long-lived service — the recipe `LLMClient` follows
for the chat model.

It wraps structurally, like `common.tracing.TracedEmbeddingService`: `rag/` asks for
something with `aembed`/`abatch_embed`, so metering needs no change inside `rag/`.

Stays a leaf like the rest of `services/llm/` — `rag/` and `eval/` import it.
"""

import uuid
from collections.abc import Callable, Sequence
from functools import cache
from time import perf_counter
from typing import Any

import structlog

from services.llm.pricing import PRICING_VERSION, price
from services.llm.schemas import LLMUsage, Operation
from services.llm.usage import UsageSink

log = structlog.get_logger(__name__)

TokenCounter = Callable[[str], int]


@cache
def _tiktoken_counter() -> TokenCounter | None:
    """cl100k_base, or None when its vocabulary cannot be loaded.

    tiktoken downloads the vocabulary on first use; an offline host without a cached
    copy fails here, and metering must not fail an embedding because of it.
    """
    try:
        import tiktoken

        encoding = tiktoken.get_encoding("cl100k_base")
    except Exception:
        log.warning("embedding.tokenizer_unavailable", fallback="chars/4")
        return None
    # disallowed_special=(): a document that happens to contain "<|endoftext|>" is
    # text to count, not a reason to raise.
    return lambda text: len(encoding.encode(text, disallowed_special=()))


def estimate_tokens(text: str) -> int:
    """Input tokens for one text, counted locally.

    Local because no provider hands a count back through this path: Ollama and
    Workers AI return none, and LangChain's `OpenAIEmbeddings` drops the one OpenAI
    sends. cl100k_base is exact for OpenAI's text-embedding-3 family and an estimate
    for everything else (bge-m3 and qwen3 have their own vocabularies) — close enough
    to price by, and far cheaper than loading each model's tokenizer. Without the
    vocabulary, ~4 characters per token.
    """
    counter = _tiktoken_counter()
    if counter is None:
        return max(1, len(text) // 4) if text else 0
    return counter(text)


class MeteredEmbeddingService:
    """An embedding service whose calls are timed, priced, logged and recorded.

    `operation` is fixed per instance rather than passed per call: `rag/` code calls
    `aembed(text, dimension)` and knows nothing of operations, so the entry point says
    which step this instance serves when it hands it in.
    """

    def __init__(
        self,
        inner: Any,
        *,
        operation: Operation,
        provider: str,
        model_name: str,
        sink: UsageSink | None = None,  # None -> usage is logged but not collected
        notebook_id: uuid.UUID | None = None,
        count_tokens: TokenCounter = estimate_tokens,
    ) -> None:
        self._inner = inner
        self._operation = operation
        self._provider = provider
        self._model_name = model_name
        self._sink = sink
        self._notebook_id = notebook_id
        # Injectable so tests assert exact counts without depending on a vocabulary.
        self._count_tokens = count_tokens

    async def aembed(self, text: str, dimension: int) -> list[float]:
        started = perf_counter()
        try:
            embedding = await self._inner.aembed(text, dimension)
        # BaseException for the reason `LLMClient.ainvoke` gives: a cancelled request
        # raises CancelledError, and the provider may have billed the call anyway.
        except BaseException as exc:
            self._emit([text], started, error=exc)
            raise
        self._emit([text], started)
        return embedding

    async def abatch_embed(self, texts: Sequence[str], dimension: int) -> list[list[float]]:
        started = perf_counter()
        try:
            embeddings = await self._inner.abatch_embed(list(texts), dimension)
        except BaseException as exc:
            self._emit(texts, started, error=exc)
            raise
        self._emit(texts, started)
        return embeddings

    def __getattr__(self, name: str) -> Any:
        # The sync methods pass straight through, unmetered: nothing on a request or
        # job path calls them, and metering them would mean a second copy of the above.
        return getattr(self._inner, name)

    def _emit(
        self, texts: Sequence[str], started: float, error: BaseException | None = None
    ) -> None:
        """Price, log and record one call. Never raises — see `LLMClient._emit`.

        One record per call, not per text and not per provider request: an ingest
        batch of 500 chunks is one row, however many HTTP requests the embedder split
        it into, which keeps the ledger at a row per step rather than per chunk.
        A failed call is counted in full — the input is what it was, and whether the
        provider billed a partial batch is not something the reply tells us.
        """
        try:
            input_tokens = sum(self._count_tokens(text) for text in texts)
            cost = price(self._model_name, input_tokens, 0, 0)
            if cost is None:
                log.warning("llm.unpriced_model", model=self._model_name)
            usage = LLMUsage(
                operation=self._operation,
                notebook_id=self._notebook_id,
                provider=self._provider,
                model=self._model_name,
                input_tokens=input_tokens,
                cost_usd=cost,
                pricing_version=PRICING_VERSION if cost is not None else None,
                latency_ms=int((perf_counter() - started) * 1000),
                status="ok" if error is None else "error",
                error_type=type(error).__name__ if error is not None else None,
            )
            # The same event as a chat call, so one log query covers all model spend.
            log.info("llm.call", text_count=len(texts), **usage.model_dump(mode="json"))
            if self._sink is not None:
                self._sink.record(usage)
        except Exception:
            log.exception(
                "llm.usage_record_failed", operation=self._operation, model=self._model_name
            )
