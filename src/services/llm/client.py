# /src/services/llm/client.py
"""The one door to a chat model (architecture.md §8.3, D14, D27).

Nothing else in the codebase calls a provider SDK or a LangChain chat model directly,
which is what makes cost coverage structural: a component that forgets to report
usage cannot exist, because it has no other way to reach a model.

`rag/` imports this module, so it must stay a leaf — no FastAPI, no SQLAlchemy, no
`config`, nothing from `api/`, `workers/`, `models/` or another `services/` module.
Building the chat model from `Settings` lives in `factory.py` for exactly that reason:
importing the client must not import `config` or a provider SDK into the engine.
"""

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

# The LangChain tag on every call `LLMClient` makes. `UsageCallbackHandler` skips a
# run carrying it, because this client has already recorded that run.
METERED_TAG = "workbooklm:metered"


class LLMClient:
    """Times, prices, logs and records every call; persists nothing.

    Cheap to construct, so build one per request or job around a long-lived chat
    model: the sink is per-request state, the model's connection pool is not.
    """

    def __init__(
        self,
        model: BaseChatModel,
        provider: str,
        model_name: str,
        sink: UsageSink | None = None,  # None -> usage is logged but not collected
        notebook_id: uuid.UUID | None = None,
    ) -> None:
        self._model = model
        self._provider = provider
        # Passed in rather than read off the model: LangChain chat classes disagree on
        # the attribute (`model_name`, `model`, `model_id`), and this string is the key
        # into the price table and the ledger's `model` column.
        self._model_name = model_name
        self._sink = sink
        # On the constructor, not on `ainvoke`: the entry point knows the notebook when
        # it builds this per-request client, and `rag/` code calling `ainvoke` should
        # not have to thread an id it has no other use for (architecture.md §8.3).
        self._notebook_id = notebook_id

    async def ainvoke(
        self,
        operation: Operation,
        messages: Sequence[BaseMessage],
        *,
        attempt: int = 1,
        **kwargs: Any,
    ) -> AIMessage:
        """Call the model once and record exactly one `LLMUsage`, whatever happens.

        Args:
            operation (Operation): The pipeline step responsible for this call.
            messages (Sequence[BaseMessage]): Sent to the model unchanged.
            attempt (int): This call's ordinal when the caller retries; each attempt
                is its own ledger row.
            **kwargs: Forwarded to the model's `ainvoke` (`stop`, `config`, ...).

        Raises:
            Whatever the model raised, after the failed attempt has been recorded.
        """
        started = perf_counter()
        try:
            response = await self._model.ainvoke(messages, **_named(operation, kwargs))
        # BaseException, not Exception: a request cancelled mid-call (a client that
        # disconnected) raises CancelledError, and the provider bills that call anyway.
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
        """Stream one call, yielding chunks, and record exactly one `LLMUsage` at the end.

        The streaming twin of `ainvoke`, and the reason `LLMClient` can stay the one
        door: a caller that needed token-by-token output would otherwise have to hold
        the `BaseChatModel` itself, and every such call would vanish from the ledger.

        Usage arrives on the *last* chunk, not the first, so the record is emitted
        after the iterator is exhausted — which means a consumer that abandons the
        stream half way (a Stop, a disconnect) records what was billed up to the
        point it stopped, through the `GeneratorExit`/`CancelledError` path below.
        Providers that only report usage when asked are configured in `factory.py`;
        one that reports nothing still gets a row, with zero tokens.

        Args:
            operation (Operation): The pipeline step responsible for this call.
            messages (Sequence[BaseMessage]): Sent to the model unchanged.
            attempt (int): This call's ordinal when the caller retries.
            **kwargs: Forwarded to the model's `astream`.

        Yields:
            AIMessageChunk: Each piece as the provider sends it. `chunk.text` is the
                text to concatenate; a chunk carrying only usage has an empty one.
        """
        started = perf_counter()
        # Accumulated rather than tracked by hand: adding AIMessageChunks is how
        # LangChain merges partial usage across providers that split it over several
        # chunks, and re-implementing that sum here would be a second, worse copy.
        accumulated: AIMessageChunk | None = None
        try:
            async for chunk in self._model.astream(messages, **_named(operation, kwargs)):
                accumulated = chunk if accumulated is None else accumulated + chunk
                yield chunk
        # A consumer that stops iterating closes this generator, which arrives here as
        # GeneratorExit. That is the Stop button, not a failure: the call happened and
        # was billed, so it is recorded with status "ok" and whatever usage had
        # arrived. Recording it as an error would put every Stop on the error rate.
        except GeneratorExit:
            self._emit(operation, self._usage_of(accumulated), started, attempt)
            raise
        # BaseException, not Exception, for the reason ainvoke gives: a cancelled
        # request raises CancelledError and the provider bills that call anyway.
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
) -> None:
    """Price, log and record one chat-model call. Never raises.

    The one copy of the ledger logic. `LLMClient` calls it for the calls it makes;
    `UsageCallbackHandler` (callbacks.py) calls it for the calls an agent makes with
    a chat model it holds itself. Two copies would drift — a price rule or a field
    fixed in one and not the other — and the usage report would disagree with
    itself depending on which engine answered.

    A failure in cost accounting must not fail the request that triggered it: a
    swallowed exception here costs one ledger row, a propagated one costs the user
    their answer.
    """
    try:
        # Providers that report nothing (and every failed call) are recorded with
        # zero tokens rather than skipped — the row still says the call happened.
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
        # Counts and money only: prompt and completion text never reach this line.
        log.info("llm.call", **usage.model_dump(mode="json"))
        if sink is not None:
            sink.record(usage)
    except Exception:
        log.exception("llm.usage_record_failed", operation=operation, model=model_name)


def _named(operation: Operation, kwargs: dict[str, Any]) -> dict[str, Any]:
    """The call's kwargs with LangChain's `run_name` set to the operation.

    That name is what a tracer shows for the call: without it every span reads
    `ChatOpenAI`, and a trace of one answer is three identical rows that have to be
    opened one by one to tell the condense from the HyDE passage from the answer.
    Set here because this is the one door every call goes through, so the span name
    and the ledger's `operation` column can never disagree. A caller that already
    chose a `run_name` keeps it.
    """
    config = dict(kwargs.get("config") or {})
    config.setdefault("run_name", operation)
    # Marks the call as already on the ledger, for `UsageCallbackHandler`: a call
    # made inside an agent run inherits the agent's handler by propagation.
    config["tags"] = [*config.get("tags", []), METERED_TAG]
    return {**kwargs, "config": config}
