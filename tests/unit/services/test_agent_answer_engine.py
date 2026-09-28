# /tests/unit/services/test_agent_answer_engine.py
"""`AgentAnswerEngine.answer` over a real Deep Agents graph and a scripted model.

The graph is real — `create_agent` and LangGraph's streaming — so
these tests check what unit tests of the translator cannot: that a `ToolMessage` in
`stream_mode="messages"` still carries its artifact, that the tool's `searching`
event lands in order with the graph's parts, and that every model turn reaches the
ledger through the run-config callback. Retrieval is faked at the pipeline, as in
test_search_notebook_tool.py.
"""

import json
import uuid
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langgraph.errors import GraphRecursionError

from config import AgentSettings, AuthSettings, InferenceSettings, LLMSettings, Settings
from rag.generation.prompts import NO_CONTEXT_ANSWER
from rag.schemas import ChatTurn, Chunk, RetrievalResult, ScoredChunk, StageTimings
from services.agent_answers import AgentAnswerEngine
from services.chat_answers import AnswerRun
from services.chat_events import to_wire

NOTEBOOK = uuid.UUID("11111111-1111-1111-1111-111111111111")
SOURCE = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")


def scored(chunk_index: int) -> ScoredChunk:
    return ScoredChunk(
        chunk=Chunk(
            source_id=SOURCE,
            source_type="text",
            chunk_index=chunk_index,
            text=f"Passage number {chunk_index}.",
            section_path=[],
        ),
        score=1.0,
        source="rrf",
    )


def search(query: str, call_id: str = "call-1", **args: object) -> tuple[str, list[dict]]:
    return "", [{"name": "search_notebook", "args": {"query": query, **args}, "id": call_id}]


def say(text: str) -> tuple[str, list[dict]]:
    return text, []


class ScriptedAgentModel(BaseChatModel):
    """Plays one scripted turn per call: `(text, tool_calls)`, streamed word by word.

    Tool calls go out as `tool_call_chunks` after the text, as a provider streams
    them. `bind_tools` returns the model itself: the script, not the tool schema,
    decides what it calls. `seen` records the messages each turn was sent.
    """

    turns: list[tuple[str, list[dict]]]
    seen: list[list[Any]] = []
    position: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-agent"

    def bind_tools(self, tools, **kwargs):
        return self

    def _next(self, messages) -> tuple[str, list[dict]]:
        self.seen.append(list(messages))
        turn = self.turns[min(self.position, len(self.turns) - 1)]
        self.position += 1
        return turn

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        raise NotImplementedError

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        text, calls = self._next(messages)
        message = AIMessage(content=text, tool_calls=calls, usage_metadata=_usage())
        return ChatResult(generations=[ChatGeneration(message=message)])

    async def _astream(self, messages, stop=None, run_manager=None, **kwargs):
        text, calls = self._next(messages)
        for word in text.split(" ") if text else []:
            yield ChatGenerationChunk(message=AIMessageChunk(content=word + " "))
        for index, call in enumerate(calls):
            chunk = {
                "name": call["name"],
                "args": json.dumps(call["args"]),
                "id": call["id"],
                "index": index,
            }
            yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=[chunk]))
        yield ChatGenerationChunk(message=AIMessageChunk(content="", usage_metadata=_usage()))


def _usage() -> dict:
    return {"input_tokens": 50, "output_tokens": 10, "total_tokens": 60}


class FakePipeline:
    def __init__(self, *results: list[ScoredChunk]) -> None:
        self._results = list(results)
        self.queries: list[str] = []
        self.calls: list[dict] = []

    async def aretrieve(self, notebook_id, query, config=None, history=None, source_ids=None):
        self.queries.append(query)
        self.calls.append(
            {
                "notebook_id": notebook_id,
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
        )


def settings(verify: bool = True, **agent) -> Settings:
    return Settings(
        _env_file=None,
        environment="test",
        auth=AuthSettings(enabled=True, provider="dev"),
        llm=LLMSettings(provider="openai", model="gpt-4o-mini", api_key="unused"),
        inference=InferenceSettings(
            sparse_enabled=False, fusion_strategy="none", verify_citations=verify
        ),
        agent=AgentSettings(**agent),
    )


class SameVectorEmbedder:
    """Embeds every text to one vector, so every citation scores 1.0."""

    async def abatch_embed(self, texts, dimension=None):
        return [[1.0] * dimension for _ in texts]


def engine(model, pipeline, embedder=None, verify=True, **agent) -> AgentAnswerEngine:
    built = AgentAnswerEngine(
        settings=settings(verify, **agent),
        chat_model=model,
        embedding_service=embedder or object(),
        vector_store=object(),
    )
    built._pipeline = lambda notebook_id, usage: pipeline
    return built


async def collect(engine_, question="What is RRF?", **kwargs) -> list[tuple[str, dict]]:
    events = engine_.answer(question, notebook_id=NOTEBOOK, **kwargs)
    return [to_wire(event) async for event in events]


def tokens(events) -> str:
    return "".join(payload["text"] for name, payload in events if name == "token")


ANSWER = "Reciprocal rank fusion scores a passage by its rank in each list it appears in [1]."


async def test_a_search_then_an_answer_becomes_searching_generating_and_tokens():
    model = ScriptedAgentModel(turns=[search("reciprocal rank fusion"), say(ANSWER)])
    events = await collect(engine(model, FakePipeline([scored(0)])))

    stages = [payload["stage"] for name, payload in events if name == "status"]
    assert stages == ["searching", "generating", "verifying"]
    statuses = [event for event in events if event[0] == "status"]
    assert statuses[0] == ("status", {"stage": "searching", "query": "reciprocal rank fusion"})
    tools = [payload for name, payload in events if name == "tool"]
    assert [t["state"] for t in tools] == ["running", "running", "done"]
    assert tools[1]["input"] == {"query": "reciprocal rank fusion", "top_k": 5}
    assert len({t["id"] for t in tools}) == 1
    assert tokens(events).strip() == ANSWER


async def test_the_search_is_bound_to_the_answers_scope_with_no_rewriting():
    model = ScriptedAgentModel(turns=[search("rrf"), say(ANSWER)])
    pipeline = FakePipeline([scored(0)])
    await collect(engine(model, pipeline), source_ids=[SOURCE])

    [searched] = pipeline.calls
    assert searched["notebook_id"] == NOTEBOOK
    assert searched["source_ids"] == [SOURCE]
    assert searched["history"] is None
    # The agent wrote the query; rewriting it again would be a wasted LLM call.
    assert searched["config"].rewrite_strategy == "none"
    assert searched["config"].condense_history_max_tokens == 0


async def test_chatter_before_the_tool_call_is_dropped():
    model = ScriptedAgentModel(
        turns=[("Let me look that up.", search("rrf")[1]), say(ANSWER)]
    )
    events = await collect(engine(model, FakePipeline([scored(0)])))

    assert "Let me" not in tokens(events)


async def test_the_tool_result_reaches_the_model_numbered():
    model = ScriptedAgentModel(turns=[search("rrf"), say(ANSWER)])
    await collect(engine(model, FakePipeline([scored(0), scored(1)])))

    tool_result = model.seen[1][-1]
    assert tool_result.type == "tool"
    assert tool_result.content.startswith("[1] ")
    assert "[2] " in tool_result.content


async def test_an_answer_without_a_search_is_replaced_by_the_abstention():
    model = ScriptedAgentModel(turns=[say(ANSWER)])
    events = await collect(engine(model, FakePipeline()))

    assert tokens(events) == NO_CONTEXT_ANSWER


async def test_every_model_turn_is_on_the_ledger():
    model = ScriptedAgentModel(turns=[search("rrf"), say(ANSWER)])
    run = AnswerRun()
    await collect(engine(model, FakePipeline([scored(0)])), run=run)

    agent_rows = [row for row in run.usage.records if row.operation.startswith("agent_")]
    assert [row.operation for row in agent_rows] == ["agent_step", "agent_step"]
    assert all(row.input_tokens == 50 for row in agent_rows)


async def test_history_is_sent_before_the_question_with_no_checkpointer():
    model = ScriptedAgentModel(turns=[search("rrf"), say(ANSWER)])
    history = [ChatTurn(role="user", content="Hi"), ChatTurn(role="assistant", content="Hello")]
    await collect(engine(model, FakePipeline([scored(0)])), history=history)

    first_turn = [m for m in model.seen[0] if m.type != "system"]
    assert [(m.type, m.text) for m in first_turn] == [
        ("human", "Hi"),
        ("ai", "Hello"),
        ("human", "What is RRF?"),
    ]


async def test_the_search_budget_is_enforced_by_the_tool_not_the_step_limit():
    """Past `max_searches` the tool refuses gently and the model answers."""
    model = ScriptedAgentModel(
        turns=[search("a", "c1"), search("b", "c2"), search("c", "c3"), say(ANSWER)]
    )
    pipeline = FakePipeline([scored(0)], [scored(1)], [scored(2)])
    events = await collect(engine(model, pipeline, max_searches=2))

    assert pipeline.queries == ["a", "b"]
    assert tokens(events).strip() == ANSWER


async def test_the_step_limit_is_a_safety_net_that_raises():
    """A model that never stops calling tools trips `recursion_limit`; the error
    propagates, and `ChatRunner` turns it into an `error` event."""
    model = ScriptedAgentModel(turns=[search("again")])
    with pytest.raises(GraphRecursionError):
        await collect(engine(model, FakePipeline(), recursion_limit=5))


async def test_each_marker_becomes_a_pending_citation_then_a_scored_one():
    model = ScriptedAgentModel(turns=[search("rrf"), say(ANSWER)])
    run = AnswerRun()
    events = await collect(
        engine(model, FakePipeline([scored(0)]), embedder=SameVectorEmbedder()), run=run
    )

    citations = [payload for name, payload in events if name == "citation"]
    assert [(c["index"], c["pending"], c["verified"]) for c in citations] == [
        (1, True, False),
        (1, False, True),
    ]
    assert citations[0]["source_ids"] == [str(SOURCE)]
    assert citations[0]["source_chunk_ids"] == [str(scored(0).chunk.point_id)]
    names = [name for name, _ in events]
    assert names.index("citation") > max(i for i, n in enumerate(names) if n == "token")
    assert len(run.retrieved_chunks) == 1


async def test_without_verification_citations_are_sent_once_and_final():
    model = ScriptedAgentModel(turns=[search("rrf"), say(ANSWER)])
    events = await collect(engine(model, FakePipeline([scored(0)]), verify=False))

    citations = [payload for name, payload in events if name == "citation"]
    assert [(c["index"], c["pending"]) for c in citations] == [(1, False)]
    assert "verifying" not in [p.get("stage") for n, p in events if n == "status"]


async def test_a_marker_with_no_source_behind_it_is_not_cited():
    model = ScriptedAgentModel(turns=[search("rrf"), say("Made up [7]. " + ANSWER)])
    events = await collect(engine(model, FakePipeline([scored(0)]), verify=False))

    assert [p["index"] for n, p in events if n == "citation"] == [1]


async def test_small_talk_is_answered_without_a_search():
    model = ScriptedAgentModel(turns=[say("Hello! Ask me about your documents.")])
    pipeline = FakePipeline()
    events = await collect(engine(model, pipeline), question="hi")

    assert tokens(events).strip() == "Hello! Ask me about your documents."
    assert pipeline.queries == []
    assert not [name for name, _ in events if name in ("tool", "citation")]


async def test_the_agents_top_k_sets_how_many_passages_retrieval_returns():
    model = ScriptedAgentModel(
        turns=[search("a", "c1", top_k=3), search("b", "c2", top_k=15), say(ANSWER)]
    )
    pipeline = FakePipeline([scored(0)], [scored(1)])
    await collect(engine(model, pipeline))

    small, large = (call["config"] for call in pipeline.calls)
    assert small.final_top_k == 3
    # A small k still fuses over the configured candidates, then keeps the top 3.
    assert (small.dense_top_k, small.sparse_top_k) == (10, 10)
    assert large.final_top_k == 15
    # A large one raises the fused list's length, or `final_top_k` would cut short.
    assert (large.dense_top_k, large.sparse_top_k) == (15, 15)
