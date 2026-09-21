# /tests/unit/services/test_llm_streaming.py
"""Streaming through the one door: chunks out, exactly one usage row behind them.

The point of `astream` existing at all is that a caller who needs tokens must not
have to hold the chat model itself — because a call made that way is a call the
ledger never sees. So these tests are about the row, not about the text.

The chat model is faked at the provider boundary, as in test_llm_client.py: an
object with `astream` yielding real `AIMessageChunk`s. Pricing, the sink and the
wrapper stay real.
"""

import uuid

import pytest
from langchain_core.messages import AIMessageChunk

from services.llm.client import LLMClient
from services.llm.usage import ListUsageSink

NOTEBOOK_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")

USAGE = {
    "input_tokens": 1_000_000,
    "output_tokens": 1_000_000,
    "total_tokens": 2_000_000,
    "input_token_details": {"cache_read": 0},
    "output_token_details": {},
}


class FakeStreamingModel:
    """Yields text chunks, then the usage-only final chunk a real provider sends."""

    def __init__(
        self,
        texts: list[str],
        usage: dict | None = USAGE,
        error: Exception | None = None,
    ):
        self._texts = texts
        self._usage = usage
        self._error = error
        self.calls: list[dict] = []

    async def astream(self, messages, **kwargs):
        self.calls.append(kwargs)
        for text in self._texts:
            yield AIMessageChunk(content=text)
            if self._error is not None:
                raise self._error
        if self._usage is not None:
            yield AIMessageChunk(content="", usage_metadata=self._usage)


def client(model, sink: ListUsageSink | None = None) -> LLMClient:
    return LLMClient(
        model=model,
        provider="openai",
        model_name="gpt-4o-mini",
        sink=sink,
        notebook_id=NOTEBOOK_ID,
    )


async def drain(stream) -> list[str]:
    return [chunk.text async for chunk in stream]


async def test_chunks_reach_the_caller_in_order():
    model = FakeStreamingModel(["Hello", " world"])
    pieces = await drain(client(model).astream("generate", []))
    # The usage-only chunk is still yielded — filtering it is the caller's choice,
    # not the wrapper's, because a caller may want the final accumulated message.
    assert "".join(pieces) == "Hello world"


async def test_one_usage_row_per_stream_not_one_per_chunk():
    sink = ListUsageSink()
    await drain(client(FakeStreamingModel(["a", "b", "c"]), sink).astream("generate", []))

    assert len(sink.records) == 1
    record = sink.records[0]
    assert record.operation == "generate"
    assert record.notebook_id == NOTEBOOK_ID
    assert record.status == "ok"


async def test_usage_arrives_on_the_last_chunk_and_is_priced():
    sink = ListUsageSink()
    await drain(client(FakeStreamingModel(["a"]), sink).astream("generate", []))

    record = sink.records[0]
    assert record.input_tokens == 1_000_000
    assert record.output_tokens == 1_000_000
    # gpt-4o-mini: $0.15/1M in, $0.60/1M out.
    assert float(record.cost_usd) == pytest.approx(0.75)


async def test_a_provider_that_reports_nothing_still_gets_a_row():
    sink = ListUsageSink()
    await drain(client(FakeStreamingModel(["a"], usage=None), sink).astream("generate", []))

    assert sink.records[0].input_tokens == 0
    assert sink.records[0].status == "ok"


async def test_a_failure_mid_stream_is_recorded_as_an_error_and_re_raised():
    sink = ListUsageSink()
    model = FakeStreamingModel(["partial"], error=RuntimeError("provider exploded"))

    with pytest.raises(RuntimeError):
        await drain(client(model, sink).astream("generate", []))

    assert sink.records[0].status == "error"
    assert sink.records[0].error_type == "RuntimeError"


async def test_abandoning_the_stream_records_the_call_as_ok_not_as_an_error():
    """The Stop button. The call happened and was billed; nothing failed.

    Recording a GeneratorExit as an error would put every Stop on the error rate,
    which is the metric that is supposed to mean "something is wrong".
    """
    sink = ListUsageSink()
    stream = client(FakeStreamingModel(["one", "two", "three"]), sink).astream("generate", [])

    async for _ in stream:
        break
    await stream.aclose()

    assert len(sink.records) == 1
    assert sink.records[0].status == "ok"
    assert sink.records[0].error_type is None
