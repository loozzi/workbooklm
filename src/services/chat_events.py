# /src/services/chat_events.py

import uuid
from typing import Literal

from pydantic import BaseModel

from rag.schemas import CitationEvent, StatusEvent, TextDoneEvent, TokenEvent


class ToolEvent(BaseModel):
    """A tool call starting or ending; later events for one `id` update the earlier ones."""

    type: Literal["tool"] = "tool"
    id: str
    name: str
    state: Literal["running", "done", "error", "stopped"]
    input: dict | None = None
    output: dict | None = None


class AnsweredEvent(BaseModel):
    """The answer is saved: the client may act on `answer_id`."""

    type: Literal["answered"] = "answered"
    session_id: uuid.UUID
    answer_id: uuid.UUID


class TitleEvent(BaseModel):
    type: Literal["title"] = "title"
    session_id: uuid.UUID
    title: str


class DoneEvent(BaseModel):
    type: Literal["done"] = "done"
    session_id: uuid.UUID
    answer_id: uuid.UUID
    generation_time_ms: int
    model_name: str | None
    chunks_used_count: int
    stopped: bool


class ErrorEvent(BaseModel):
    type: Literal["error"] = "error"
    message: str


# What an engine yields; `TextDoneEvent` never leaves the run.
EngineEvent = StatusEvent | TokenEvent | CitationEvent | TextDoneEvent | ToolEvent

# What a thread publishes (architecture.md §7.2).
ChatEvent = (
    StatusEvent
    | TokenEvent
    | CitationEvent
    | ToolEvent
    | AnsweredEvent
    | TitleEvent
    | DoneEvent
    | ErrorEvent
)

TERMINAL = (DoneEvent, ErrorEvent)


def to_wire(event: ChatEvent) -> tuple[str, dict]:
    """The one place a typed event becomes the SSE `event:` name and `data:` payload."""
    data = event.model_dump(mode="json", exclude={"type"})
    if isinstance(event, StatusEvent | ToolEvent):  # optional fields are absent, not null
        data = {key: value for key, value in data.items() if value is not None}
    return event.type, data
