# /src/agents/stream.py

import re
from typing import Any

import structlog
from langchain_core.messages import AIMessageChunk, ToolMessage

from agents.citations import NumberedSource, collect_sources
from agents.tools.search_notebook import STAGE_SEARCHING
from rag.generation.prompts import NO_CONTEXT_ANSWER
from rag.schemas import ScoredChunk
from services.chat_stream import EVENT_STATUS, EVENT_TOKEN, EVENT_TOOL

log = structlog.get_logger(__name__)

SEARCH_TOOL_NAME = "search_notebook"
TASK_TOOL_NAME = "task"
STAGE_GENERATING = "generating"
STAGE_DELEGATING = "delegating"

TOOL_RUNNING = "running"
TOOL_DONE = "done"
TOOL_ERROR = "error"
TOOL_PREVIEW_CHARS = 300

# A reply to "hi" needs no search, but a long sourceless reply is the model answering
# from its own knowledge, which the abstention replaces.
SMALL_TALK_MAX_CHARS = 300
_MARKER = re.compile(r"\[\s*\d")

FLUSH_MIN_SENTENCE_CHARS = 80
FLUSH_CHARS = 200
_SENTENCE_END = re.compile(r"[.!?。](\s|$)|\n")

_BUFFERING = "buffering"
_STREAMING = "streaming"
_TOOL = "tool"


class StreamTranslator:
    """One answer's graph parts in, wire events out, and the sources seen on the way."""

    def __init__(self) -> None:
        self._artifacts: list[list[NumberedSource]] = []
        self._has_source = False
        self._searched = False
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
        if part.get("type") == "custom":
            return self._custom(part["data"])
        if part.get("type") != "messages":
            return []
        message, _metadata = part["data"]
        namespace = tuple(part.get("ns") or ())

        if isinstance(message, ToolMessage):
            self._collect(message)
            events = [_tool_finished(message)]
            return events + (self._end_turn() if not namespace else [])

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
        events = self._flush() if self._is_small_talk() else []
        events += self._end_turn()
        if not self._generating_sent:
            log.info("agent.no_sources", artifacts=len(self._artifacts))
            events += [
                (EVENT_STATUS, {"stage": STAGE_GENERATING}),
                (EVENT_TOKEN, {"text": NO_CONTEXT_ANSWER}),
            ]
            self._generating_sent = True
        return events

    def _custom(self, data: Any) -> list[tuple[str, dict]]:
        """A `search_notebook` announcing itself through `runtime.stream_writer`."""
        if not isinstance(data, dict) or data.get("stage") != STAGE_SEARCHING:
            return []
        status = {"stage": STAGE_SEARCHING, "query": data.get("query")}
        events: list[tuple[str, dict]] = [(EVENT_STATUS, status)]
        if call_id := data.get("tool_call_id"):
            events.append(
                (
                    EVENT_TOOL,
                    {
                        "id": call_id,
                        "name": SEARCH_TOOL_NAME,
                        "state": TOOL_RUNNING,
                        "input": {"query": data.get("query"), "top_k": data.get("top_k")},
                    },
                )
            )
        return events

    def _is_small_talk(self) -> bool:
        """A short, uncited final reply from a run that never searched."""
        if self._searched or self._has_source or self._turn_state != _BUFFERING:
            return False
        text = "".join(self._buffer).strip()
        return 0 < len(text) <= SMALL_TALK_MAX_CHARS and not _MARKER.search(text)

    def _collect(self, message: ToolMessage) -> None:
        if message.name != SEARCH_TOOL_NAME:
            return
        self._searched = True
        if not message.artifact:
            return
        self._artifacts.append(list(message.artifact))
        self._has_source = True

    def _tool_call(self, message: AIMessageChunk) -> list[tuple[str, dict]]:
        if self._turn_state == _STREAMING:
            log.warning("agent.narration_leaked", turn=self._turn_id)
        self._turn_state = _TOOL
        self._buffer.clear()
        events: list[tuple[str, dict]] = []
        # Only a call's first chunk carries its name; the rest stream its arguments.
        for chunk in message.tool_call_chunks:
            if not chunk.get("name") or not chunk.get("id"):
                continue
            if chunk["name"] == TASK_TOOL_NAME:
                events.append((EVENT_STATUS, {"stage": STAGE_DELEGATING}))
            events.append(
                (EVENT_TOOL, {"id": chunk["id"], "name": chunk["name"], "state": TOOL_RUNNING})
            )
        return events

    def _end_turn(self) -> list[tuple[str, dict]]:
        """Close the current turn."""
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


def _tool_finished(message: ToolMessage) -> tuple[str, dict]:
    """A tool's result as a `tool` event: its state and what it returned, trimmed."""
    output: dict[str, Any] = {}
    if message.name == SEARCH_TOOL_NAME and message.artifact:
        output["hits"] = len(message.artifact)
        output["sources"] = [
            {
                "index": s.index,
                "source_id": str(s.chunk.chunk.source_id),
                "chunk_id": str(s.chunk.chunk.point_id),
                "text": s.chunk.chunk.text[:TOOL_PREVIEW_CHARS],
            }
            for s in message.artifact
        ]
    else:
        output["text"] = message.text[:TOOL_PREVIEW_CHARS]
    return EVENT_TOOL, {
        "id": message.tool_call_id,
        "name": message.name,
        "state": TOOL_ERROR if message.status == "error" else TOOL_DONE,
        "output": output,
    }


def _looks_like_an_answer(text: str) -> bool:
    if len(text) >= FLUSH_CHARS:
        return True
    return len(text) >= FLUSH_MIN_SENTENCE_CHARS and _SENTENCE_END.search(text) is not None
