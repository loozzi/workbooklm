# /src/agents/stream.py
"""From the agent's graph stream to wire events (architecture.md §5.7, §6.2).

`agent.astream(..., stream_mode="messages", subgraphs=True, version="v2")` yields
every message chunk of every node in every namespace: the main agent's turns, the
`search_notebook` results, a subagent's whole conversation. Only the main agent's
*final* turn is the answer. `StreamTranslator` decides what reaches the user:

| Graph part                                              | Wire                     |
|---------------------------------------------------------|--------------------------|
| main agent (`ns == ()`), text, no tool call             | `token`, buffered — below|
| anything under a `tools:` namespace (a subagent)        | nothing                  |
| main agent calls `task`                                 | `status` `delegating`    |
| `search_notebook` `ToolMessage`, any namespace          | nothing; artifact kept   |
| any other `ToolMessage`                                 | nothing                  |

`status searching` does not pass through here: the tool pushes it onto the run's
queue itself, at the moment it starts searching.

A plain synchronous class fed one part at a time, rather than an async generator
over the stream, so its rules are tested with hand-built parts and no graph.
"""

import re
from typing import Any

import structlog
from langchain_core.messages import AIMessageChunk, ToolMessage

from agents.citations import NumberedSource, collect_sources
from rag.generation.prompts import NO_CONTEXT_ANSWER
from rag.schemas import ScoredChunk
from services.chat_stream import EVENT_STATUS, EVENT_TOKEN

log = structlog.get_logger(__name__)

SEARCH_TOOL_NAME = "search_notebook"
# Deep Agents' subagent tool. Only offered when subagents are on (§5.7).
TASK_TOOL_NAME = "task"
STAGE_GENERATING = "generating"
STAGE_DELEGATING = "delegating"

# When a buffered turn is judged to be the answer rather than pre-tool chatter: a
# finished sentence of at least this length, or this much text with no tool call at
# all. Chatter ("Let me look that up.") is short, and a tool call follows it within
# a few chunks; an answer's first sentence usually runs longer. A sentence alone is
# not enough — "Let me check." is one — which is why the two thresholds combine.
FLUSH_MIN_SENTENCE_CHARS = 80
FLUSH_CHARS = 200
_SENTENCE_END = re.compile(r"[.!?。](\s|$)|\n")

# Where the main agent's turn stands.
_BUFFERING = "buffering"  # text held back: chatter or answer, not yet known
_STREAMING = "streaming"  # judged to be the answer: text goes out as it arrives
_TOOL = "tool"  # the turn called a tool: its text is dropped


class StreamTranslator:
    """One answer's graph parts in, wire events out, and the sources seen on the way.

    Two rules on top of the table above:

    - **Buffer each main-agent turn** until it shows what it is. A tool call drops
      the buffered text: tokens on the wire cannot be taken back, and "Let me look
      that up…" is not part of the answer. Enough text with no tool call flushes the
      buffer, and the rest of the turn streams live.
    - **No token before a source.** Nothing is flushed until a `search_notebook`
      artifact with at least one passage has been collected, so the agent cannot be
      the engine that answers from its own knowledge (D6, §8). A run that ends with
      no source publishes `NO_CONTEXT_ANSWER` instead of whatever the model wrote.

    `status generating` goes out just before the first flushed token. `retrieving` is
    never sent: `searching` replaces it.
    """

    def __init__(self) -> None:
        self._artifacts: list[list[NumberedSource]] = []
        self._has_source = False
        self._turn_id: str | None = None
        self._turn_state = _BUFFERING
        self._buffer: list[str] = []
        self._generating_sent = False

    @property
    def sources(self) -> list[ScoredChunk]:
        """The answer's sources, index order: `sources[n - 1]` is what `[n]` names."""
        return collect_sources(self._artifacts)

    def feed(self, part: dict[str, Any]) -> list[tuple[str, dict]]:
        """Translate one `version="v2"` stream part: `{"type", "ns", "data"}`."""
        if part.get("type") != "messages":
            return []
        message, _metadata = part["data"]
        namespace = tuple(part.get("ns") or ())

        if isinstance(message, ToolMessage):
            # Collected in every namespace: a subagent's searches are this answer's
            # sources too, and they share the run's numbering.
            self._collect(message)
            return self._end_turn() if not namespace else []

        # A subagent's text is internal. Its report reaches the main agent as the
        # `task` tool's result, and the main agent's answer is what the user reads.
        if any(segment.startswith("tools:") for segment in namespace):
            return []
        if not isinstance(message, AIMessageChunk):
            return []

        events: list[tuple[str, dict]] = []
        if message.id != self._turn_id:
            events += self._end_turn()
            self._turn_id = message.id

        if message.tool_call_chunks:
            events += self._tool_call(message)

        text = message.text
        if text and self._turn_state != _TOOL:
            if self._turn_state == _STREAMING:
                events.append((EVENT_TOKEN, {"text": text}))
            else:
                self._buffer.append(text)
                if self._has_source and _looks_like_an_answer("".join(self._buffer)):
                    events += self._flush()
        return events

    def finish(self) -> list[tuple[str, dict]]:
        """The stream ended: the last turn was the answer, whatever its length."""
        events = self._end_turn()
        if not self._generating_sent:
            # Nothing reached the user, so either no search found anything or the
            # model answered without searching. Both end the same way (§5.7).
            log.info("agent.no_sources", artifacts=len(self._artifacts))
            events += [
                (EVENT_STATUS, {"stage": STAGE_GENERATING}),
                (EVENT_TOKEN, {"text": NO_CONTEXT_ANSWER}),
            ]
            self._generating_sent = True
        return events

    def _collect(self, message: ToolMessage) -> None:
        if message.name != SEARCH_TOOL_NAME or not message.artifact:
            return
        self._artifacts.append(list(message.artifact))
        self._has_source = True

    def _tool_call(self, message: AIMessageChunk) -> list[tuple[str, dict]]:
        if self._turn_state == _STREAMING:
            # Text already on the wire, then a tool call: the buffer judged chatter
            # to be an answer. It cannot be retracted; the log is how the thresholds
            # get tuned.
            log.warning("agent.narration_leaked", turn=self._turn_id)
        self._turn_state = _TOOL
        self._buffer.clear()
        # The tool name rides on the first chunk of each call only.
        return [
            (EVENT_STATUS, {"stage": STAGE_DELEGATING})
            for chunk in message.tool_call_chunks
            if chunk.get("name") == TASK_TOOL_NAME
        ]

    def _end_turn(self) -> list[tuple[str, dict]]:
        """Close the current turn. A turn still buffering had no tool call, so it was
        an answer: flushed if it rests on a source, dropped for `finish` otherwise."""
        events = self._flush() if self._turn_state == _BUFFERING and self._has_source else []
        self._turn_id = None
        self._turn_state = _BUFFERING
        self._buffer.clear()
        return events

    def _flush(self) -> list[tuple[str, dict]]:
        text = "".join(self._buffer)
        self._buffer.clear()
        self._turn_state = _STREAMING
        if not text:
            return []
        events: list[tuple[str, dict]] = []
        if not self._generating_sent:
            events.append((EVENT_STATUS, {"stage": STAGE_GENERATING}))
            self._generating_sent = True
        events.append((EVENT_TOKEN, {"text": text}))
        return events


def _looks_like_an_answer(text: str) -> bool:
    if len(text) >= FLUSH_CHARS:
        return True
    return len(text) >= FLUSH_MIN_SENTENCE_CHARS and _SENTENCE_END.search(text) is not None
