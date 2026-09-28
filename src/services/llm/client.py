# /src/services/llm/client.py

import uuid
from collections.abc import AsyncIterator, Sequence
from time import perf_counter
from typing import Any

import structlog
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, UsageMetadata

from services.llm.pricing import PRICING_VERSION, price
from services.llm.schemas import LLMUsage, Operation
from services.llm.usage import UsageSink

log = structlog.get_logger(__name__)

METERED_TAG = "workbooklm:metered"


class LLMClient:
    """Times, prices, logs and records every call; persists nothing."""

    def __init__(
        self,
        model: BaseChatModel,
        provider: str,
        model_name: str,
        sink: UsageSink | None = None,
        notebook_id: uuid.UUID | None = None,
    ) -> None:
        self._model = model
        self._provider = provider
        self._model_name = model_name
        self._sink = sink
        self._notebook_id = notebook_id

    async def ainvoke(
        self,
        operation: Operation,
        messages: Sequence[BaseMessage],
        *,
        attempt: int = 1,
        **kwargs: Any,
    ) -> AIMessage:
        """Call the model once and record exactly one `LLMUsage`, whatever happens."""
        started = perf_counter()
        try:
            response = await self._model.ainvoke(messages, **_named(operation, kwargs))
        except BaseException as exc:
            self._emit(operation, None, started, attempt, error=exc)
            raise
        self._emit(operation, response.usage_metadata, started, attempt)
        return response

    async def astream(
        self,
        operation: Operation,
        messages: Sequence[BaseMessage],
        *,
        attempt: int = 1,
        **kwargs: Any,
    ) -> AsyncIterator[AIMessageChunk]:
        """Stream one call, yielding chunks, and record exactly one `LLMUsage` at the end."""
        started = perf_counter()
        accumulated: AIMessageChunk | None = None
        try:
            async for chunk in self._model.astream(messages, **_named(operation, kwargs)):
                accumulated = chunk if accumulated is None else accumulated + chunk
                yield chunk
        except GeneratorExit:
            self._emit(operation, self._usage_of(accumulated), started, attempt)
            raise
        except BaseException as exc:
            self._emit(operation, self._usage_of(accumulated), started, attempt, error=exc)
            raise
        self._emit(operation, self._usage_of(accumulated), started, attempt)

    @staticmethod
    def _usage_of(accumulated: AIMessageChunk | None) -> UsageMetadata | None:
        return accumulated.usage_metadata if accumulated is not None else None

    def _emit(
        self,
        operation: Operation,
        usage_metadata: UsageMetadata | None,
        started: float,
        attempt: int,
        error: BaseException | None = None,
    ) -> None:
        record_call(
            self._sink,
            operation=operation,
            provider=self._provider,
            model_name=self._model_name,
            notebook_id=self._notebook_id,
            usage_metadata=usage_metadata,
            latency_ms=int((perf_counter() - started) * 1000),
            attempt=attempt,
            error=error,
        )


def record_call(
    sink: UsageSink | None,
    *,
    operation: Operation,
    provider: str,
    model_name: str,
    notebook_id: uuid.UUID | None,
    usage_metadata: UsageMetadata | None,
    latency_ms: int,
    attempt: int = 1,
    error: BaseException | None = None,
    **log_fields: Any,
) -> None:
    """Price, log and record one model call. Never raises."""
    try:
        metadata = usage_metadata or {}
        input_tokens = metadata.get("input_tokens", 0)
        output_tokens = metadata.get("output_tokens", 0)
        cached_input_tokens = metadata.get("input_token_details", {}).get("cache_read", 0)

        cost = price(model_name, input_tokens, output_tokens, cached_input_tokens)
        if cost is None:
            log.warning("llm.unpriced_model", model=model_name)

        usage = LLMUsage(
            operation=operation,
            notebook_id=notebook_id,
            provider=provider,
            model=model_name,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cached_input_tokens=cached_input_tokens,
            cost_usd=cost,
            pricing_version=PRICING_VERSION if cost is not None else None,
            latency_ms=latency_ms,
            status="ok" if error is None else "error",
            error_type=type(error).__name__ if error is not None else None,
            attempt=attempt,
        )
        log.info("llm.call", **log_fields, **usage.model_dump(mode="json"))
        if sink is not None:
            sink.record(usage)
    except Exception:
        log.exception("llm.usage_record_failed", operation=operation, model=model_name)


def _named(operation: Operation, kwargs: dict[str, Any]) -> dict[str, Any]:
    """The call's kwargs with LangChain's `run_name` set to the operation."""
    config = dict(kwargs.get("config") or {})
    config.setdefault("run_name", operation)
    config["tags"] = [*config.get("tags", []), METERED_TAG]
    return {**kwargs, "config": config}
