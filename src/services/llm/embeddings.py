# /src/services/llm/embeddings.py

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
    """cl100k_base, or None when its vocabulary cannot be loaded."""
    try:
        import tiktoken

        encoding = tiktoken.get_encoding("cl100k_base")
    except Exception:
        log.warning("embedding.tokenizer_unavailable", fallback="chars/4")
        return None
    return lambda text: len(encoding.encode(text, disallowed_special=()))


def estimate_tokens(text: str) -> int:
    """Input tokens for one text, counted locally."""
    counter = _tiktoken_counter()
    if counter is None:
        return max(1, len(text) // 4) if text else 0
    return counter(text)


class MeteredEmbeddingService:
    """An embedding service whose calls are timed, priced, logged and recorded."""

    def __init__(
        self,
        inner: Any,
        *,
        operation: Operation,
        provider: str,
        model_name: str,
        sink: UsageSink | None = None,
        notebook_id: uuid.UUID | None = None,
        count_tokens: TokenCounter = estimate_tokens,
    ) -> None:
        self._inner = inner
        self._operation = operation
        self._provider = provider
        self._model_name = model_name
        self._sink = sink
        self._notebook_id = notebook_id
        self._count_tokens = count_tokens

    async def aembed(self, text: str, dimension: int) -> list[float]:
        started = perf_counter()
        try:
            embedding = await self._inner.aembed(text, dimension)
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
        return getattr(self._inner, name)

    def _emit(
        self, texts: Sequence[str], started: float, error: BaseException | None = None
    ) -> None:
        """Price, log and record one call. Never raises — see `LLMClient._emit`."""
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
            log.info("llm.call", text_count=len(texts), **usage.model_dump(mode="json"))
            if self._sink is not None:
                self._sink.record(usage)
        except Exception:
            log.exception(
                "llm.usage_record_failed", operation=self._operation, model=self._model_name
            )
