# /src/agents/stream.py

import re
from typing import Any

import structlog
from langchain_core.messages import AIMessageChunk, ToolMessage

from agents.citations import NumberedSource, collect_sources
from agents.tools.search_notebook import STAGE_SEARCHING
from rag.generation.prompts import NO_CONTEXT_ANSWER
from rag.schemas import ScoredChunk
from services.chat_stream import EVENT_STATUS, EVENT_TOKEN

log = structlog.get_logger(__name__)

SEARCH_TOOL_NAME = "search_notebook"
TASK_TOOL_NAME = "task"
STAGE_GENERATING = "generating"
STAGE_DELEGATING = "delegating"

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
            return self._end_turn() if not namespace else []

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
            log.info("agent.no_sources", artifacts=len(self._artifacts))
            events += [
                (EVENT_STATUS, {"stage": STAGE_GENERATING}),
                (EVENT_TOKEN, {"text": NO_CONTEXT_ANSWER}),
            ]
            self._generating_sent = True
        return events

    def _custom(self, data: Any) -> list[tuple[str, dict]]:
        """A `search_notebook` announcing itself through `runtime.stream_writer`."""
        if isinstance(data, dict) and data.get("stage") == STAGE_SEARCHING:
            return [(EVENT_STATUS, data)]
        return []

    def _collect(self, message: ToolMessage) -> None:
        if message.name != SEARCH_TOOL_NAME or not message.artifact:
            return
        self._artifacts.append(list(message.artifact))
        self._has_source = True

    def _tool_call(self, message: AIMessageChunk) -> list[tuple[str, dict]]:
        if self._turn_state == _STREAMING:
            log.warning("agent.narration_leaked", turn=self._turn_id)
        self._turn_state = _TOOL
        self._buffer.clear()
        return [
            (EVENT_STATUS, {"stage": STAGE_DELEGATING})
            for chunk in message.tool_call_chunks
            if chunk.get("name") == TASK_TOOL_NAME
        ]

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


def _looks_like_an_answer(text: str) -> bool:
    if len(text) >= FLUSH_CHARS:
        return True
    return len(text) >= FLUSH_MIN_SENTENCE_CHARS and _SENTENCE_END.search(text) is not None
