# /tests/unit/services/test_usage_callback.py
"""`UsageCallbackHandler`: one ledger row per chat-model run the agent makes itself.

The model is a real `BaseChatModel` subclass rather than a duck-typed fake, because
what is under test is LangChain's callback plumbing — that start, end, error and
cancel reach the handler with the run's metadata, and that a handler in the run
config reaches a model called inside a nested runnable.
"""

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import RunnableLambda

from services.llm.callbacks import UsageCallbackHandler
from services.llm.client import LLMClient
from services.llm.usage import ListUsageSink

USAGE = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}


class ScriptedChatModel(BaseChatModel):
    """Replies "one two three" with `USAGE`; streams it word by word, usage last.

    `hold` makes the stream wait after its first chunk until the test releases it,
    which is where the cancellation test cancels.
    """

    fail: bool = False
    hold: asyncio.Event | None = None
    streamed_first: asyncio.Event | None = None

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        raise NotImplementedError

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        if self.fail:
            raise RuntimeError("provider down")
        message = AIMessage(content="one two three", usage_metadata=USAGE)
        return ChatResult(generations=[ChatGeneration(message=message)])

    async def _astream(
        self, messages, stop=None, run_manager=None, **kwargs: Any
    ) -> AsyncIterator[ChatGenerationChunk]:
        for i, word in enumerate(["one ", "two ", "three"]):
            yield ChatGenerationChunk(message=AIMessageChunk(content=word))
            if i == 0 and self.hold is not None:
                if self.streamed_first is not None:
                    self.streamed_first.set()
                await self.hold.wait()
        yield ChatGenerationChunk(message=AIMessageChunk(content="", usage_metadata=USAGE))


def handler(sink: ListUsageSink, **kwargs) -> UsageCallbackHandler:
    return UsageCallbackHandler(sink, provider="openai", model_name="gpt-4o-mini", **kwargs)


def config(h: UsageCallbackHandler, **metadata) -> dict:
    return {"callbacks": [h], "metadata": metadata}


async def test_an_invoked_turn_is_one_agent_step_row_with_its_usage():
    sink = ListUsageSink()

    await ScriptedChatModel().ainvoke([HumanMessage("hi")], config=config(handler(sink)))

    [row] = sink.records
    assert row.operation == "agent_step"
    assert (row.input_tokens, row.output_tokens) == (100, 20)
    assert row.status == "ok"
    assert row.provider == "openai"
    assert row.model == "gpt-4o-mini"
    # Priced by the same function `LLMClient` uses, not left unpriced.
    assert row.cost_usd is not None


async def test_a_streamed_turn_reads_the_usage_from_its_last_chunk():
    sink = ListUsageSink()

    async for _ in ScriptedChatModel().astream([HumanMessage("hi")], config=config(handler(sink))):
        pass

    [row] = sink.records
    assert (row.input_tokens, row.output_tokens) == (100, 20)


@pytest.mark.parametrize(
    ("agent_name", "operation"),
    [(None, "agent_step"), ("workbooklm", "agent_step"), ("researcher", "agent_subagent")],
)
async def test_a_run_inside_another_named_agent_is_a_subagent_turn(agent_name, operation):
    """Deep Agents stamps `lc_agent_name` on the main agent's runs as well, so only a
    name other than the main agent's marks a subagent."""
    sink = ListUsageSink()
    h = handler(sink, main_agent_name="workbooklm")

    await ScriptedChatModel().ainvoke(
        [HumanMessage("hi")], config=config(h, lc_agent_name=agent_name)
    )

    assert [row.operation for row in sink.records] == [operation]


async def test_a_failed_turn_is_recorded_and_the_error_still_propagates():
    sink = ListUsageSink()

    with pytest.raises(RuntimeError):
        await ScriptedChatModel(fail=True).ainvoke(
            [HumanMessage("hi")], config=config(handler(sink))
        )

    [row] = sink.records
    assert row.status == "error"
    assert row.error_type == "RuntimeError"


async def test_a_turn_cancelled_mid_stream_is_recorded_exactly_once():
    """Stop cancels the answer task while the model streams. The provider billed the
    call, so it gets a row — one, not zero and not two."""
    sink = ListUsageSink()
    model = ScriptedChatModel(hold=asyncio.Event(), streamed_first=asyncio.Event())

    async def consume() -> None:
        async for _ in model.astream([HumanMessage("hi")], config=config(handler(sink))):
            pass

    task = asyncio.create_task(consume())
    await model.streamed_first.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    [row] = sink.records
    assert row.operation == "agent_step"
    assert row.status == "error"
    assert row.error_type == "CancelledError"


async def test_a_handler_in_the_run_config_reaches_a_model_called_inside_a_nested_runnable():
    """The propagation D47 relies on to cover subagents without wiring each one."""
    sink = ListUsageSink()
    model = ScriptedChatModel()

    async def inner(question: str) -> str:
        reply = await model.ainvoke([HumanMessage(question)])
        return reply.text

    outer = RunnableLambda(inner)
    await outer.ainvoke("hi", config=config(handler(sink)))

    assert [row.operation for row in sink.records] == ["agent_step"]


async def test_a_call_through_llm_client_inside_the_run_is_not_billed_twice():
    """`LLMClient` records its own calls; the propagated handler must skip them."""
    agent_sink, client_sink = ListUsageSink(), ListUsageSink()
    client = LLMClient(ScriptedChatModel(), "openai", "gpt-4o-mini", sink=client_sink)

    async def tool_body(question: str) -> str:
        reply = await client.ainvoke("query_rewrite", [HumanMessage(question)])
        return reply.text

    await RunnableLambda(tool_body).ainvoke("hi", config=config(handler(agent_sink)))

    assert [row.operation for row in client_sink.records] == ["query_rewrite"]
    assert agent_sink.records == []
