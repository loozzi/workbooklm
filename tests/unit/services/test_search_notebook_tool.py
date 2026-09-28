# /tests/unit/services/test_search_notebook_tool.py
"""`search_notebook`: reads its run from the runtime context, sources on the artifact.

The context's `search` is a plain async function here: scoping and pipeline config
belong to the engine that binds it (test_agent_answer_engine.py). The tool is invoked
with a tool call carrying a hand-built `ToolRuntime`, which is what `ToolNode` injects
inside a graph, so the `ToolMessage` checked here is the one the engine will see.
"""

import uuid

import pytest
from langchain.tools import ToolRuntime
from langchain_core.messages import ToolMessage
from pydantic import ValidationError

from agents.citations import CitationNumbering, NumberedSource
from agents.state import AgentContext
from agents.tools.search_notebook import BUDGET_SPENT, NO_PASSAGES, search_notebook
from rag.schemas import Chunk, ScoredChunk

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


class Run:
    """One answer's context and what the tool wrote: scripted hits, queries, stream parts."""

    def __init__(self, *results: list[ScoredChunk], max_searches: int = 3) -> None:
        self._results = list(results)
        self.queries: list[str] = []
        self.top_ks: list[int] = []
        self.written: list[object] = []
        self.context = AgentContext(
            search=self._search,
            numbering=CitationNumbering(max_searches=max_searches, context_token_budget=10_000),
        )

    async def _search(self, query: str, top_k: int) -> list[ScoredChunk]:
        self.queries.append(query)
        self.top_ks.append(top_k)
        return self._results.pop(0) if self._results else []

    async def call(self, query: str, call_id: str = "call-1", **args: object) -> ToolMessage:
        runtime = ToolRuntime(
            state={},
            context=self.context,
            config={},
            stream_writer=self.written.append,
            tool_call_id=call_id,
            store=None,
        )
        return await search_notebook.ainvoke(
            {
                "type": "tool_call",
                "id": call_id,
                "name": search_notebook.name,
                "args": {"query": query, "runtime": runtime, **args},
            }
        )


def test_the_model_can_set_only_the_query_and_how_many():
    """Constraint 9: a scope argument would let the model — or an instruction inside a
    source — choose which notebook to read. `tool_call_schema` is what the model is
    bound to; the injected `runtime` is in `args_schema` but never reaches it."""
    schema = search_notebook.tool_call_schema.model_json_schema()

    assert list(schema["properties"]) == ["query", "top_k"]
    assert schema["required"] == ["query"]
    top_k = schema["properties"]["top_k"]
    assert (top_k["minimum"], top_k["maximum"], top_k["default"]) == (1, 20, 5)


async def test_the_result_carries_numbered_passages_for_the_model_and_sources_for_the_engine():
    run = Run([scored(0), scored(1)])

    message = await run.call("q")

    assert run.queries == ["q"]
    assert message.content.startswith("[1] (Intro)\nPassage number 0.")
    assert "[2] (Intro)\nPassage number 1." in message.content
    assert all(isinstance(source, NumberedSource) for source in message.artifact)
    assert [source.index for source in message.artifact] == [1, 2]
    assert message.artifact[0].chunk.chunk.chunk_index == 0


async def test_a_second_search_continues_the_numbering():
    run = Run([scored(0)], [scored(1), scored(0)])

    await run.call("first", "call-1")
    second = await run.call("second", "call-2")

    assert [source.index for source in second.artifact] == [2, 1]
    assert second.content.startswith("[2] ")


async def test_each_search_announces_itself_with_its_query():
    run = Run([scored(0)])

    await run.call("what is RRF?")

    assert run.written == [
        {"stage": "searching", "query": "what is RRF?", "top_k": 5, "tool_call_id": "call-1"}
    ]


async def test_no_hits_is_a_message_for_the_model_not_an_error():
    run = Run([])

    message = await run.call("q")

    assert message.content == NO_PASSAGES
    assert message.artifact == []
    assert message.status == "success"


async def test_past_max_searches_the_tool_answers_without_searching():
    run = Run([scored(0)], [scored(1)], max_searches=1)

    await run.call("first", "call-1")
    refused = await run.call("second", "call-2")

    assert refused.content == BUDGET_SPENT
    assert refused.artifact == []
    assert run.queries == ["first"]
    assert len(run.written) == 1


async def test_top_k_reaches_the_search_and_is_bounded():
    run = Run([scored(0)])

    await run.call("q", top_k=12)
    assert run.top_ks == [12]

    with pytest.raises(ValidationError):
        await run.call("q", top_k=100)
