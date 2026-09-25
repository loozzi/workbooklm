# /tests/unit/services/test_search_notebook_tool.py
"""`search_notebook`: scope from the closure, sources on the artifact, budgets enforced.

The pipeline is faked at `aretrieve`: what is under test is what the tool does around
a search — which scope and config it passes, what the model reads, what the engine
collects — and the pipeline has its own tests. The tool is invoked with a tool call,
the way LangGraph's `ToolNode` invokes it, so the `ToolMessage` checked here is the
one the engine will see in the stream.
"""

import asyncio
import uuid

from langchain_core.messages import ToolMessage

from agents.citations import CitationNumbering, NumberedSource
from agents.tools.search_notebook import (
    BUDGET_SPENT,
    NO_PASSAGES,
    make_search_tool,
)
from rag.schemas import Chunk, RetrievalConfig, RetrievalResult, ScoredChunk, StageTimings

NOTEBOOK = uuid.UUID("11111111-1111-1111-1111-111111111111")
SOURCE = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")


def scored(chunk_index: int) -> ScoredChunk:
    return ScoredChunk(
        chunk=Chunk(
            source_id=SOURCE,
            source_type="text",
            chunk_index=chunk_index,
            text=f"Passage number {chunk_index}.",
            section_path=["Intro"],
        ),
        score=1.0,
        source="rrf",
    )


class FakePipeline:
    """A `RetrievalPipeline` shape: records each call, returns scripted chunks in turn."""

    def __init__(self, *results: list[ScoredChunk]) -> None:
        self._results = list(results)
        self.calls: list[dict] = []

    async def aretrieve(self, notebook_id, query, config=None, history=None, source_ids=None):
        self.calls.append(
            {
                "notebook_id": notebook_id,
                "query": query,
                "config": config,
                "history": history,
                "source_ids": source_ids,
            }
        )
        chunks = self._results.pop(0) if self._results else []
        return RetrievalResult(
            chunks=chunks,
            original_query=query,
            standalone_query=query,
            rewritten_query=[query],
            config=config,
            timings=StageTimings(),
            candidate_count=len(chunks),
            source_ids=source_ids,
        )


def build(pipeline, *, max_searches: int = 3, source_ids=None):
    events: asyncio.Queue = asyncio.Queue()
    tool = make_search_tool(
        notebook_id=NOTEBOOK,
        source_ids=source_ids,
        pipeline=pipeline,
        config=RetrievalConfig(),
        numbering=CitationNumbering(max_searches=max_searches, context_token_budget=10_000),
        events=events,
    )
    return tool, events


async def call(tool, query: str, call_id: str = "call-1") -> ToolMessage:
    return await tool.ainvoke(
        {"type": "tool_call", "id": call_id, "name": tool.name, "args": {"query": query}}
    )


def test_the_model_can_set_only_the_query():
    """Constraint 9: a scope argument would let the model — or an instruction inside a
    source — choose which notebook to read. Adding one to the signature fails here."""
    tool, _ = build(FakePipeline())

    schema = tool.args_schema.model_json_schema()

    assert list(schema["properties"]) == ["query"]
    assert schema["required"] == ["query"]


async def test_a_search_uses_the_closed_over_scope_and_no_rewriting():
    selected = [SOURCE]
    pipeline = FakePipeline([scored(0)])
    tool, _ = build(pipeline, source_ids=selected)

    await call(tool, "what is RRF?")

    [searched] = pipeline.calls
    assert searched["notebook_id"] == NOTEBOOK
    assert searched["source_ids"] == selected
    assert searched["query"] == "what is RRF?"
    assert searched["history"] is None
    # The agent wrote the query; rewriting it again would be a wasted LLM call.
    assert searched["config"].rewrite_strategy == "none"
    assert searched["config"].condense_history_max_tokens == 0


async def test_the_result_carries_numbered_passages_for_the_model_and_sources_for_the_engine():
    pipeline = FakePipeline([scored(0), scored(1)])
    tool, _ = build(pipeline)

    message = await call(tool, "q")

    assert message.content.startswith("[1] (Intro)\nPassage number 0.")
    assert "[2] (Intro)\nPassage number 1." in message.content
    assert all(isinstance(source, NumberedSource) for source in message.artifact)
    assert [source.index for source in message.artifact] == [1, 2]
    assert message.artifact[0].chunk.chunk.chunk_index == 0


async def test_a_second_search_continues_the_numbering():
    pipeline = FakePipeline([scored(0)], [scored(1), scored(0)])
    tool, _ = build(pipeline)

    await call(tool, "first", "call-1")
    second = await call(tool, "second", "call-2")

    assert [source.index for source in second.artifact] == [2, 1]
    assert second.content.startswith("[2] ")


async def test_each_search_announces_itself_with_its_query():
    tool, events = build(FakePipeline([scored(0)]))

    await call(tool, "what is RRF?")

    assert events.get_nowait() == ("status", {"stage": "searching", "query": "what is RRF?"})
    assert events.empty()


async def test_no_hits_is_a_message_for_the_model_not_an_error():
    tool, _ = build(FakePipeline([]))

    message = await call(tool, "q")

    assert message.content == NO_PASSAGES
    assert message.artifact == []
    assert message.status == "success"


async def test_past_max_searches_the_tool_answers_without_searching():
    pipeline = FakePipeline([scored(0)], [scored(1)])
    tool, events = build(pipeline, max_searches=1)

    await call(tool, "first", "call-1")
    events.get_nowait()
    refused = await call(tool, "second", "call-2")

    assert refused.content == BUDGET_SPENT
    assert refused.artifact == []
    assert len(pipeline.calls) == 1
    assert events.empty()
