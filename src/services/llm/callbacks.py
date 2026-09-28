# /src/services/llm/callbacks.py

import uuid
from time import perf_counter
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import BaseMessage, UsageMetadata
from langchain_core.outputs import ChatGeneration, LLMResult

from services.llm.client import METERED_TAG, record_call
from services.llm.schemas import Operation
from services.llm.usage import UsageSink

AGENT_NAME_KEY = "lc_agent_name"


class UsageCallbackHandler(BaseCallbackHandler):
    """Records one `LLMUsage` per chat-model run: on end, on error, and on cancel."""

    run_inline = True
    raise_error = False

    def __init__(
        self,
        sink: UsageSink | None,
        *,
        provider: str,
        model_name: str,
        notebook_id: uuid.UUID | None = None,
        main_agent_name: str | None = None,
    ) -> None:
        super().__init__()
        self._sink = sink
        self._provider = provider
        self._model_name = model_name
        self._notebook_id = notebook_id
        self._main_agent_name = main_agent_name
        self._runs: dict[uuid.UUID, tuple[Operation, float]] = {}

    def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: uuid.UUID,
        parent_run_id: uuid.UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        if METERED_TAG in (tags or []):
            return
        self._runs[run_id] = (self._operation(metadata or {}), perf_counter())

    def on_llm_end(self, response: LLMResult, *, run_id: uuid.UUID, **kwargs: Any) -> None:
        self._finish(run_id, response, None)

    def on_llm_error(
        self, error: BaseException, *, run_id: uuid.UUID, **kwargs: Any
    ) -> None:
        response = kwargs.get("response")
        self._finish(run_id, response, None if isinstance(error, GeneratorExit) else error)

    def _operation(self, metadata: dict[str, Any]) -> Operation:
        agent_name = metadata.get(AGENT_NAME_KEY)
        if agent_name is not None and agent_name != self._main_agent_name:
            return "agent_subagent"
        return "agent_step"

    def _finish(
        self,
        run_id: uuid.UUID,
        response: LLMResult | None,
        error: BaseException | None,
    ) -> None:
        started = self._runs.pop(run_id, None)
        if started is None:
            return
        operation, started_at = started
        record_call(
            self._sink,
            operation=operation,
            provider=self._provider,
            model_name=self._model_name,
            notebook_id=self._notebook_id,
            usage_metadata=_usage_of(response),
            latency_ms=int((perf_counter() - started_at) * 1000),
            error=error,
        )


def _usage_of(response: LLMResult | None) -> UsageMetadata | None:
    """The usage on the run's message: the streamed chunks merged, or the one reply."""
    if response is None:
        return None
    for generations in response.generations:
        for generation in generations:
            if isinstance(generation, ChatGeneration):
                usage = getattr(generation.message, "usage_metadata", None)
                if usage:
                    return usage
    return None
