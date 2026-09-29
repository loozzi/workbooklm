# /src/services/chat_answers.py

import time
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Protocol

import structlog
from openinference.semconv.trace import SpanAttributes

from common.tracing import SpanHandle, current_span
from models.chat import ChatMessage, ChatSession
from rag.schemas import CitationEvent, StatusEvent, StatusStage, TextDoneEvent, TokenEvent
from repo.chat import ChatRepository, CitationDraft
from services.answer_timings import AnswerTimings, elapsed_ms
from services.chat_events import (
    AnsweredEvent,
    ChatEvent,
    DoneEvent,
    EngineEvent,
    ToolEvent,
    to_wire,
)
from services.chat_runner import StopSignal
from services.ledger import SessionFactory, best_effort, record_usage
from services.llm.usage import ListUsageSink, UsageSink

log = structlog.get_logger(__name__)


@dataclass
class AnswerRun:
    """The scratch pad one run and its engine share, beside the event stream."""

    retrieved_chunks: list[dict] | None = None
    usage: ListUsageSink = field(default_factory=ListUsageSink)
    timings: AnswerTimings = field(default_factory=AnswerTimings)


class AnswerEngineProtocol(Protocol):
    """Produces one answer as a stream of events."""

    # The engine yields `text_done` once the text and its citations are final; the answer
    # is saved there, so only citation scores may follow. Without it, the end saves it.
    def answer(self, question: str, **kwargs: object) -> AsyncIterator[EngineEvent]: ...


class FollowupSuggesterProtocol(Protocol):
    """Offers questions to ask after an answer. Must not raise for a model failure."""

    async def suggest_followups(
        self,
        question: str,
        answer: str,
        passages: Sequence[str],
        *,
        notebook_id: uuid.UUID | None = None,
        usage: UsageSink | None = None,
    ) -> list[str]: ...


class PlaceholderAnswerEngine:
    """A stand-in that echoes the question back, one word at a time."""

    async def answer(self, question: str, **_: object) -> AsyncIterator[EngineEvent]:
        yield StatusEvent(stage=StatusStage.GENERATING)
        for word in f"You asked: {question}".split():
            yield TokenEvent(text=f"{word} ")


@dataclass
class AnswerDraft:
    """What an engine's events add up to: text, citations, their scores, tool calls."""

    citations: dict[int, CitationDraft] = field(default_factory=dict)
    verdicts: dict[int, tuple[float, bool]] = field(default_factory=dict)
    _text: list[str] = field(default_factory=list)
    _tool_calls: dict[str, dict] = field(default_factory=dict)

    @property
    def text(self) -> str:
        return "".join(self._text).strip()

    def apply(self, event: EngineEvent) -> None:
        if isinstance(event, TokenEvent):
            self._text.append(event.text)
        elif isinstance(event, CitationEvent):
            draft = CitationDraft.of(event)
            if draft.ordinal in self.citations:  # the scored copy of a pending citation
                self.verdicts[draft.ordinal] = (draft.confidence, draft.verified)
            else:
                self.citations[draft.ordinal] = draft
        elif isinstance(event, ToolEvent):
            self._record_tool(to_wire(event)[1])

    def _record_tool(self, data: dict) -> None:
        """Merge one `tool` event into its call's entry; a finished call stays finished."""
        previous = self._tool_calls.get(data["id"], {})
        merged = {**previous, **data}
        if previous.get("state", "running") != "running":
            merged["state"] = previous["state"]
        self._tool_calls[data["id"]] = merged

    def tool_calls(self) -> list[dict] | None:
        """The calls to store: one still running when the answer ended was stopped."""
        calls = [
            {**call, "state": "stopped"} if call.get("state") == "running" else call
            for call in self._tool_calls.values()
        ]
        return calls or None


@dataclass(kw_only=True)
class AnswerJob:
    """One question's run: the engine's events, with `answered`, then `done`."""

    # A failure before `answered` propagates (the runner turns it into `error`); after it,
    # the answer is saved, so the run still ends in `done`.

    engine: AnswerEngineProtocol
    session_factory: SessionFactory
    session_id: uuid.UUID
    message_id: uuid.UUID
    question: str
    notebook_id: uuid.UUID | None = None
    source_ids: Sequence[uuid.UUID] | None = None
    model_name: str | None = None
    user_id: uuid.UUID | None = None

    run: AnswerRun = field(default_factory=AnswerRun, init=False)
    draft: AnswerDraft = field(default_factory=AnswerDraft, init=False)
    answer_id: uuid.UUID | None = field(default=None, init=False)
    stopped: bool = field(default=False, init=False)

    async def __call__(self, stop: StopSignal) -> AsyncIterator[ChatEvent]:
        started = time.perf_counter()
        span = current_span()
        span.set(
            **{
                SpanAttributes.INPUT_VALUE: self.question,
                "workbooklm.session_id": str(self.session_id),
                "workbooklm.notebook_id": str(self.notebook_id),
            }
        )
        try:
            async for event in self._stream(stop, started, span):
                yield event
        except Exception:
            if self.answer_id is None:
                await record_usage(
                    self.session_factory,
                    self.run.usage.records,
                    user_id=self.user_id,
                    session_id=self.session_id,
                )
                self._report(started, span, "failed")
                raise
            log.warning("chat.after_answered_failed", exc_info=True)

        async for event in self._finish(started, span):
            yield event

    async def _stream(
        self, stop: StopSignal, started: float, span: SpanHandle
    ) -> AsyncIterator[ChatEvent]:
        """The engine's events, with `answered` in place of `text_done`."""
        history_started = time.perf_counter()
        async with self.session_factory() as session:
            history = await ChatRepository(session).conversation(self.session_id, self.message_id)
        self.run.timings.history_ms = elapsed_ms(history_started)

        async for event in self.engine.answer(
            self.question,
            notebook_id=self.notebook_id,
            history=history,
            source_ids=self.source_ids,
            run=self.run,
        ):
            self.draft.apply(event)
            if isinstance(event, TokenEvent) and self.run.timings.ttft_ms is None:
                self.run.timings.ttft_ms = elapsed_ms(started)
            if isinstance(event, TextDoneEvent):
                # Saved before the scores, so they never hold up `answered`.
                for saved in await self._persist(stop, span):
                    yield saved
            else:
                yield event
            if stop.requested:
                break

        if self.answer_id is None:
            for event in await self._persist(stop, span):
                yield event

    async def _persist(self, stop: StopSignal, span: SpanHandle) -> list[ChatEvent]:
        """Save the answer as it stands; return `answered` to announce it."""
        if self.answer_id is not None:
            return []
        started = time.perf_counter()
        text = self.draft.text
        span.set(**{SpanAttributes.OUTPUT_VALUE: text})
        self.stopped = stop.requested

        async with self.session_factory() as session:
            chat_session = await session.get(ChatSession, self.session_id)
            answer = await ChatRepository(session).append_answer(
                chat_session,
                await session.get(ChatMessage, self.message_id),
                text,
                model_name=self.model_name,
                citations=list(self.draft.citations.values()),
                retrieved_chunks=self.run.retrieved_chunks,
                tool_calls=self.draft.tool_calls(),
                stopped=self.stopped,
            )
            await session.commit()
            self.answer_id = answer.id
        self.run.timings.persist_ms = elapsed_ms(started)

        return [AnsweredEvent(session_id=self.session_id, answer_id=self.answer_id)]

    async def _finish(self, started: float, span: SpanHandle) -> AsyncIterator[ChatEvent]:
        """Late citation scores and the usage ledger, then `done`."""
        verdicts = self.draft.verdicts
        if verdicts:
            await best_effort(
                self.session_factory,
                lambda s: ChatRepository(s).record_verdicts(self.answer_id, verdicts),
                "chat.citation.verdicts_write_failed",
                citations=len(verdicts),
                answer_id=str(self.answer_id),
            )

        await record_usage(
            self.session_factory,
            self.run.usage.records,
            user_id=self.user_id,
            session_id=self.session_id,
            answer_id=self.answer_id,
        )
        self._report(started, span, "stopped" if self.stopped else "answered")
        yield DoneEvent(
            session_id=self.session_id,
            answer_id=self.answer_id,
            generation_time_ms=int(round(self.run.timings.total_ms, 1)),
            model_name=self.model_name,
            chunks_used_count=len(self.run.retrieved_chunks or []),
            stopped=self.stopped,
        )

    def _report(self, started: float, span: SpanHandle, outcome: str) -> None:
        """Close the clock and publish the breakdown: one log line, and the root span."""
        self.run.timings.total_ms = elapsed_ms(started)
        fields = self.run.timings.fields()
        log.info(
            "chat.answer.timings",
            outcome=outcome,
            session_id=str(self.session_id),
            notebook_id=str(self.notebook_id) if self.notebook_id is not None else None,
            **fields,
        )
        span.set(**{f"workbooklm.latency.{name}": value for name, value in fields.items()})

