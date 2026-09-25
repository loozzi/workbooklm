# /src/services/llm/callbacks.py
"""The ledger for chat-model calls that do not go through `LLMClient` (D47, §8.3).

`create_deep_agent` holds the chat model and calls it itself, so none of its turns
pass through `LLMClient` and none would reach `llm_calls`. `UsageCallbackHandler`
closes that gap from the outside: passed in the run config
(`agent.astream(..., config={"callbacks": [handler]})`), it is propagated by
LangChain to every runnable nested inside the run — the agent's own turns, a
subagent's graph, a middleware's internal call — so coverage is the default rather
than something checked per subagent. An `AgentMiddleware` with `awrap_model_call`
was the rejected alternative: it covers only the stack it was added to, and how
deepagents assembles each subagent's stack is not ours to depend on.

The pricing and the `LLMUsage` itself come from `record_call`, the same function
`LLMClient` uses, so the two doors write identical rows.

Imports `langchain_core` and this package only, so `services/llm/` stays a leaf.
"""

import uuid
from time import perf_counter
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import BaseMessage, UsageMetadata
from langchain_core.outputs import ChatGeneration, LLMResult

from services.llm.client import METERED_TAG, record_call
from services.llm.schemas import Operation
from services.llm.usage import UsageSink

# The metadata key LangChain's `create_agent` (and so Deep Agents) stamps on every
# run inside an agent graph: the agent's name, or None when it was built without one.
AGENT_NAME_KEY = "lc_agent_name"


class UsageCallbackHandler(BaseCallbackHandler):
    """Records one `LLMUsage` per chat-model run: on end, on error, and on cancel.

    Keyed by `run_id` from start to finish, because an agent can have several model
    runs in flight (parallel subagents) and each must be timed and labelled on its
    own. The operation is fixed at start, when the run's metadata is visible.

    `run_inline`: LangChain would otherwise run a sync handler in a thread pool for
    an async run, and the start/end pair of one run could land out of order.
    """

    run_inline = True
    # A handler bug is swallowed by `record_call`; it must never end the agent run.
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
        """
        Args:
            sink (UsageSink | None): Where rows go — the answer's `run.usage`.
            provider (str): As `LLMClient` takes it: the ledger's `provider` column.
            model_name (str): The price-table key. Passed in, not read off the run,
                for `LLMClient`'s reason: chat classes disagree on the attribute.
            notebook_id (uuid.UUID | None): Stamped on every row.
            main_agent_name (str | None): The `name` the main agent was built with.
                Deep Agents stamps `lc_agent_name` on the main agent's runs too, so a
                subagent is a run whose name is set and is not this one.
        """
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
        # A call made through `LLMClient` inside the run — a tool whose pipeline
        # condenses or rewrites, say — inherits this handler by propagation, and
        # `LLMClient` has already recorded it. Counting it here too would bill it twice.
        if METERED_TAG in (tags or []):
            return
        self._runs[run_id] = (self._operation(metadata or {}), perf_counter())

    def on_llm_end(self, response: LLMResult, *, run_id: uuid.UUID, **kwargs: Any) -> None:
        self._finish(run_id, response, None)

    def on_llm_error(
        self, error: BaseException, *, run_id: uuid.UUID, **kwargs: Any
    ) -> None:
        # LangChain passes what had been generated so far as `response` — for a
        # stream cut off mid-way (Stop cancels the task), whatever usage had arrived.
        response = kwargs.get("response")
        # GeneratorExit is a consumer that stopped reading, as in `LLMClient.astream`:
        # the call happened and was billed, and it is not a failure.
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
        # `pop`, so a run is recorded once whatever LangChain sends afterwards; a run
        # never started here (a metered one, or a non-chat LLM) is not recorded at all.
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
    """The usage on the run's message: the streamed chunks merged, or the one reply.

    LangChain merges a streamed run's chunks into the generation it hands `on_llm_end`,
    so the usage that arrived on the last chunk is on this message either way.
    """
    if response is None:
        return None
    for generations in response.generations:
        for generation in generations:
            if isinstance(generation, ChatGeneration):
                usage = getattr(generation.message, "usage_metadata", None)
                if usage:
                    return usage
    return None
