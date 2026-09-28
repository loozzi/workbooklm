# /tests/unit/services/test_stream_translator.py
"""`StreamTranslator`: which graph parts reach the wire, and when.

Parts are built by hand in the `version="v2"` shape the agent streams —
`{"type": "messages", "ns": ..., "data": (message, metadata)}` — so each rule is
tested on its own. `test_agent_answer_engine.py` runs the same translator over a
real Deep Agents graph.
"""

import uuid

from langchain_core.messages import AIMessageChunk, ToolMessage

from agents.citations import NumberedSource
from agents.stream import FLUSH_CHARS, StreamTranslator
from rag.generation.prompts import NO_CONTEXT_ANSWER
from rag.schemas import Chunk, ScoredChunk
from services.chat_events import to_wire

SUBAGENT_NS = ("tools:0b9e1ad8-856c-7ddd-6bdd-b5f637882da9",)
ANSWER = (
    "Reciprocal rank fusion adds one over sixty plus the rank for every list a "
    "passage appears in, so agreement between retrievers wins [1]. "
)


def scored(chunk_index: int) -> ScoredChunk:
    return ScoredChunk(
        chunk=Chunk(
            source_id=uuid.uuid4(),
            source_type="text",
            chunk_index=chunk_index,
            text=f"passage {chunk_index}",
            section_path=[],
        ),
        score=1.0,
        source="rrf",
    )


def part(message, ns=()) -> dict:
    return {"type": "messages", "ns": ns, "data": (message, {})}


def text(turn: str, content: str, ns=()) -> dict:
    return part(AIMessageChunk(content=content, id=turn), ns)


def tool_call(turn: str, name: str = "search_notebook", ns=()) -> dict:
    return part(
        AIMessageChunk(
            content="",
            id=turn,
            tool_call_chunks=[{"name": name, "args": "{}", "id": f"call-{turn}", "index": 0}],
        ),
        ns,
    )


def search_result(*indexes: int, ns=()) -> dict:
    artifact = [NumberedSource(index=i, chunk=scored(i)) for i in indexes]
    return part(
        ToolMessage(content="…", tool_call_id="c", name="search_notebook", artifact=artifact),
        ns,
    )


def run(*parts: dict) -> tuple[StreamTranslator, list[tuple[str, dict]]]:
    translator = StreamTranslator()
    events = [event for p in parts for event in translator.feed(p)]
    return translator, [to_wire(event) for event in events + translator.finish()]


def tokens(events) -> str:
    return "".join(payload["text"] for name, payload in events if name == "token")


def test_chatter_before_a_tool_call_never_reaches_the_wire():
    _, events = run(
        text("t1", "Let me look "),
        text("t1", "that up."),
        tool_call("t1"),
        search_result(1),
        text("t2", ANSWER),
    )

    assert tokens(events) == ANSWER
    assert "Let me" not in tokens(events)


def test_generating_is_sent_once_just_before_the_first_token():
    _, events = run(tool_call("t1"), search_result(1), text("t2", ANSWER), text("t2", "More."))

    names = [(name, payload.get("stage")) for name, payload in events if name != "tool"]
    assert names[0] == ("status", "generating")
    assert names.count(("status", "generating")) == 1
    assert all(name == "token" for name, _ in names[1:])


def test_a_long_answer_streams_live_once_it_is_known_to_be_one():
    """Past the flush threshold the buffer is released and the rest goes out as it
    arrives, rather than the whole answer waiting for the end of the turn."""
    translator = StreamTranslator()
    for p in (tool_call("t1"), search_result(1)):
        translator.feed(p)

    first = [to_wire(event) for event in translator.feed(text("t2", "x" * FLUSH_CHARS))]
    second = [to_wire(event) for event in translator.feed(text("t2", " and then"))]

    assert [name for name, _ in first] == ["status", "token"]
    assert second == [("token", {"text": " and then"})]


def test_a_short_final_answer_is_flushed_when_the_run_ends():
    _, events = run(tool_call("t1"), search_result(1), text("t2", "Yes [1]."))

    assert tokens(events) == "Yes [1]."


def test_no_token_before_a_source_and_no_answer_without_one():
    """A model that answers from its own knowledge is replaced by the abstention."""
    translator, events = run(text("t1", ANSWER * 3))

    assert tokens(events) == NO_CONTEXT_ANSWER
    assert translator.sources == []


def test_a_short_reply_without_a_search_is_small_talk_and_reaches_the_wire():
    _, events = run(text("t1", "Hi! Ask me anything "), text("t1", "about your sources."))

    assert tokens(events) == "Hi! Ask me anything about your sources."
    assert ("status", {"stage": "generating"}) in events


def test_a_short_sourceless_reply_with_a_marker_is_still_replaced():
    _, events = run(text("t1", "RRF uses k = 60 [1]."))

    assert tokens(events) == NO_CONTEXT_ANSWER


def test_searches_that_found_nothing_end_in_the_abstention():
    empty = part(ToolMessage(content="No passages", tool_call_id="c", name="search_notebook",
                             artifact=[]))
    _, events = run(tool_call("t1"), empty, text("t2", "I could not find it."))

    assert tokens(events) == NO_CONTEXT_ANSWER


def test_sources_are_collected_from_every_namespace_once_per_index():
    translator, _ = run(
        tool_call("t1", name="task"),
        text("s1", "sub chatter", ns=SUBAGENT_NS),
        tool_call("s1", ns=SUBAGENT_NS),
        search_result(1, 2, ns=SUBAGENT_NS),
        text("s2", "Subagent report [1][2].", ns=SUBAGENT_NS),
        part(ToolMessage(content="Subagent report [1][2].", tool_call_id="t", name="task")),
        tool_call("t2"),
        search_result(3, 1),
        text("t3", ANSWER),
    )

    assert [s.chunk.chunk_index for s in translator.sources] == [1, 2, 3]


def test_a_subagents_text_stays_internal():
    _, events = run(
        tool_call("t1", name="task"),
        search_result(1, ns=SUBAGENT_NS),
        text("s2", ANSWER, ns=SUBAGENT_NS),
        part(ToolMessage(content="report", tool_call_id="t", name="task")),
        text("t2", "Final [1]."),
    )

    assert events[0] == ("tool", {"id": "call-t1", "name": "task", "state": "running"})
    assert tokens(events) == "Final [1]."


def test_other_stream_modes_are_ignored():
    translator = StreamTranslator()

    assert translator.feed({"type": "updates", "ns": (), "data": {}}) == []


def test_the_tools_custom_part_becomes_a_searching_status_and_a_running_tool():
    translator = StreamTranslator()
    announced = {"stage": "searching", "query": "what is RRF?", "top_k": 5, "tool_call_id": "c1"}

    events = translator.feed({"type": "custom", "ns": (), "data": announced})

    assert [to_wire(event) for event in events] == [
        ("status", {"stage": "searching", "query": "what is RRF?"}),
        (
            "tool",
            {
                "id": "c1",
                "name": "search_notebook",
                "state": "running",
                "input": {"query": "what is RRF?", "top_k": 5},
            },
        ),
    ]
    assert translator.feed({"type": "custom", "ns": (), "data": {"other": 1}}) == []


def test_a_tool_call_runs_then_finishes_with_its_sources():
    _, events = run(tool_call("t1"), search_result(1, 2))

    tool_events = [payload for name, payload in events if name == "tool"]
    assert tool_events[0] == {"id": "call-t1", "name": "search_notebook", "state": "running"}
    finished = tool_events[1]
    assert (finished["id"], finished["state"]) == ("c", "done")
    assert finished["output"]["hits"] == 2
    assert [s["index"] for s in finished["output"]["sources"]] == [1, 2]


def test_a_tool_error_and_a_subagents_tools_are_reported():
    _, events = run(
        part(ToolMessage(content="boom", tool_call_id="e", name="task", status="error")),
        search_result(3, ns=SUBAGENT_NS),
    )

    tool_events = [payload for name, payload in events if name == "tool"]
    assert tool_events[0] == {
        "id": "e",
        "name": "task",
        "state": "error",
        "output": {"text": "boom"},
    }
    assert tool_events[1]["output"]["hits"] == 1
