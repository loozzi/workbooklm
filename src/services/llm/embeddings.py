# /src/services/llm/embeddings.py

import uuid
from collections.abc import Awaitable, Callable, Sequence
from functools import cache
from time import perf_counter
from typing import Any

import structlog

from services.llm.client import record_call
from services.llm.schemas import Operation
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
        return await self._metered([text], lambda: self._inner.aembed(text, dimension))

    async def abatch_embed(self, texts: Sequence[str], dimension: int) -> list[list[float]]:
        return await self._metered(texts, lambda: self._inner.abatch_embed(list(texts), dimension))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def _metered(self, texts: Sequence[str], call: Callable[[], Awaitable[Any]]) -> Any:
        started = perf_counter()
        error: BaseException | None = None
        try:
            return await call()
        except BaseException as exc:
            error = exc
            raise
        finally:
            record_call(
                self._sink,
                operation=self._operation,
                provider=self._provider,
                model_name=self._model_name,
                notebook_id=self._notebook_id,
                usage_metadata={"input_tokens": sum(self._count_tokens(t) for t in texts)},
                latency_ms=int((perf_counter() - started) * 1000),
                error=error,
                text_count=len(texts),
            )
