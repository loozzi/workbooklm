# /tests/unit/services/test_llm_client.py
"""The one door to a chat model: every call, successful or not, becomes one LLMUsage.

The chat model is faked at the provider boundary only — an object with `ainvoke`
returning a real `AIMessage` carrying real `usage_metadata`. Pricing, the sink and
the wrapper itself stay real, because what is under test is the record they produce.
"""

import asyncio
import uuid
from decimal import Decimal

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from structlog.testing import capture_logs

from services.llm.client import METERED_TAG, LLMClient
from services.llm.pricing import PRICING_VERSION
from services.llm.schemas import LLMUsage
from services.llm.usage import ListUsageSink


class RateLimitError(Exception):
    """Stands in for a provider SDK's exception; only its class name reaches the ledger."""


class FakeChatModel:
    def __init__(self, response: AIMessage | None = None, error: Exception | None = None):
        self._response = response
        self._error = error
        self.calls: list[tuple[list, dict]] = []

    async def ainvoke(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        if self._error is not None:
            raise self._error
        return self._response


def reply(usage_metadata: dict | None) -> AIMessage:
    return AIMessage(content="an answer", usage_metadata=usage_metadata)


FULL_USAGE = {
    "input_tokens": 1_000_000,
    "output_tokens": 1_000_000,
    "total_tokens": 2_000_000,
    "input_token_details": {"cache_read": 400_000, "cache_creation": 0, "audio": 0},
    "output_token_details": {"reasoning": 0, "audio": 0},
}


class ExplodingSink:
    def record(self, usage: LLMUsage) -> None:
        raise RuntimeError("ledger is down")


NOTEBOOK_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")


def client_for(
    model: FakeChatModel,
    sink=None,
    model_name: str = "gpt-4o-mini",
    notebook_id: uuid.UUID | None = None,
) -> LLMClient:
    return LLMClient(
        model=model, provider="openai", model_name=model_name, sink=sink, notebook_id=notebook_id
    )


async def test_a_successful_call_records_tokens_and_cost() -> None:
    sink = ListUsageSink()
    model = FakeChatModel(reply(FULL_USAGE))

    response = await client_for(model, sink).ainvoke("generate", [HumanMessage("hi")])

    assert response.content == "an answer"
    [usage] = sink.records
    assert usage.operation == "generate"
    assert usage.provider == "openai"
    assert usage.model == "gpt-4o-mini"
    assert usage.input_tokens == 1_000_000
    assert usage.output_tokens == 1_000_000
    assert usage.cached_input_tokens == 400_000
    # 600k * 0.15 + 400k * 0.075 + 1M * 0.60 per 1M = 0.09 + 0.03 + 0.60
    assert usage.cost_usd == Decimal("0.72")
    assert usage.pricing_version == PRICING_VERSION
    assert usage.status == "ok"
    assert usage.error_type is None
    assert usage.latency_ms >= 0
    # Built without a notebook, as eval and the CLIs build it: unattributed, not guessed.
    assert usage.notebook_id is None


async def test_every_record_names_the_notebook_the_client_was_built_for() -> None:
    sink = ListUsageSink()
    ok = client_for(FakeChatModel(reply(FULL_USAGE)), sink, notebook_id=NOTEBOOK_ID)
    failing = client_for(FakeChatModel(error=RateLimitError()), sink, notebook_id=NOTEBOOK_ID)

    await ok.ainvoke("generate", [])
    with pytest.raises(RateLimitError):
        await failing.ainvoke("generate", [])

    assert [usage.notebook_id for usage in sink.records] == [NOTEBOOK_ID, NOTEBOOK_ID]


async def test_the_log_line_names_the_notebook() -> None:
    # The route binds no notebook into the log context, so without this an `llm.call`
    # line from the API could not be traced to a notebook at all.
    client = client_for(FakeChatModel(reply(FULL_USAGE)), notebook_id=NOTEBOOK_ID)

    with capture_logs() as logs:
        await client.ainvoke("generate", [])

    [line] = [entry for entry in logs if entry["event"] == "llm.call"]
    assert line["notebook_id"] == "22222222-2222-2222-2222-222222222222"


async def test_arguments_reach_the_model_unchanged() -> None:
    """Unchanged except for `run_name`, which names the call's trace span, and the
    tag that tells `UsageCallbackHandler` the call is already on the ledger."""
    model = FakeChatModel(reply(FULL_USAGE))
    messages = [HumanMessage("hi")]

    await client_for(model).ainvoke("generate", messages, stop=["\n"])

    assert model.calls == [
        (messages, {"stop": ["\n"], "config": {"run_name": "generate", "tags": [METERED_TAG]}})
    ]


async def test_the_operation_names_the_run_unless_the_caller_did() -> None:
    model = FakeChatModel(reply(FULL_USAGE))

    await client_for(model).ainvoke(
        "hyde", [HumanMessage("hi")], config={"run_name": "mine", "tags": ["t"]}
    )

    assert model.calls[0][1]["config"] == {"run_name": "mine", "tags": ["t", METERED_TAG]}


async def test_a_failed_call_is_recorded_and_the_error_still_propagates() -> None:
    sink = ListUsageSink()
    error = RateLimitError("slow down")
    model = FakeChatModel(error=error)

    with pytest.raises(RateLimitError) as raised:
        await client_for(model, sink).ainvoke("query_rewrite", [HumanMessage("hi")], attempt=2)

    assert raised.value is error
    [usage] = sink.records
    assert usage.status == "error"
    assert usage.error_type == "RateLimitError"
    assert usage.operation == "query_rewrite"
    assert usage.attempt == 2
    assert usage.input_tokens == 0


async def test_a_cancelled_call_is_still_recorded() -> None:
    # A client that disconnects cancels the request mid-call; the provider bills it anyway.
    sink = ListUsageSink()

    with pytest.raises(asyncio.CancelledError):
        await client_for(FakeChatModel(error=asyncio.CancelledError()), sink).ainvoke(
            "generate", []
        )

    [usage] = sink.records
    assert usage.error_type == "CancelledError"


async def test_a_response_without_usage_metadata_is_recorded_with_zero_tokens() -> None:
    sink = ListUsageSink()

    response = await client_for(FakeChatModel(reply(None)), sink).ainvoke("generate", [])

    assert response.content == "an answer"
    [usage] = sink.records
    assert (usage.input_tokens, usage.output_tokens, usage.cached_input_tokens) == (0, 0, 0)
    assert usage.status == "ok"


async def test_an_unknown_model_keeps_its_token_counts_but_has_no_cost() -> None:
    sink = ListUsageSink()
    model = FakeChatModel(reply(FULL_USAGE))

    await client_for(model, sink, model_name="no-such-model").ainvoke("generate", [])

    [usage] = sink.records
    assert usage.input_tokens == 1_000_000
    assert usage.cost_usd is None
    assert usage.pricing_version is None


async def test_a_broken_sink_never_costs_the_caller_their_answer() -> None:
    model = FakeChatModel(reply(FULL_USAGE))

    response = await client_for(model, ExplodingSink()).ainvoke("generate", [])

    assert response.content == "an answer"


async def test_without_a_sink_the_call_still_goes_through() -> None:
    response = await client_for(FakeChatModel(reply(FULL_USAGE))).ainvoke("generate", [])

    assert response.content == "an answer"
