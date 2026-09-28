# /src/services/chat_answers.py

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

import structlog
from openinference.semconv.trace import SpanAttributes

from common.tracing import SpanHandle, current_span
from models.chat import ChatMessage, ChatSession
from rag.generation.titler import fallback_title
from rag.schemas import Citation, StatusStage
from repo.chat import ChatRepository, CitationDraft
from services.answer_timings import AnswerTimings, elapsed_ms
from services.chat_runner import StopSignal
from services.chat_stream import (
    EVENT_ANSWERED,
    EVENT_CITATION,
    EVENT_DONE,
    EVENT_STATUS,
    EVENT_SUGGESTIONS,
    EVENT_TITLE,
    EVENT_TOKEN,
    EVENT_TOOL,
)
from services.ledger import SessionFactory, best_effort, record_usage
from services.llm.usage import ListUsageSink, UsageSink

log = structlog.get_logger(__name__)

TITLE_WAIT_SECONDS = 10.0
SUGGESTIONS_WAIT_SECONDS = 15.0

Event = tuple[str, dict]


@dataclass
class AnswerRun:
    """The scratch pad one run and its engine share, beside the event stream."""

    retrieved_chunks: list[dict] | None = None
    passages: list[str] = field(default_factory=list)
    usage: ListUsageSink = field(default_factory=ListUsageSink)
    timings: AnswerTimings = field(default_factory=AnswerTimings)


class AnswerEngineProtocol(Protocol):
    """Produces one answer as a stream of events."""

    def answer(self, question: str, **kwargs: object) -> AsyncIterator[Event]: ...


class SessionTitlerProtocol(Protocol):
    """Names a session from its first question. Must not raise for a model failure."""

    async def title(
        self, question: str, *, notebook_id: uuid.UUID | None = None, usage: UsageSink | None = None
    ) -> str: ...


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


class TruncatingTitler:
    """The question itself, cut to fit: the titler for a stack without a model."""

    async def title(self, question: str, **_: object) -> str:
        return fallback_title(question)


class PlaceholderAnswerEngine(TruncatingTitler):
    """A stand-in that echoes the question back, one word at a time."""

    async def answer(self, question: str, **_: object) -> AsyncIterator[Event]:
        yield EVENT_STATUS, {"stage": "generating"}
        for word in f"You asked: {question}".split():
            yield EVENT_TOKEN, {"text": f"{word} "}


@dataclass(kw_only=True)
class AnswerJob:
    """One question's run: the engine's events, then `answered`, `suggestions` and `done`."""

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
    titler: SessionTitlerProtocol | None = None
    suggester: FollowupSuggesterProtocol | None = None
    user_id: uuid.UUID | None = None

    run: AnswerRun = field(default_factory=AnswerRun, init=False)
    answer_id: uuid.UUID | None = field(default=None, init=False)
    stopped: bool = field(default=False, init=False)
    _text: list[str] = field(default_factory=list, init=False)
    _citations: dict[int, CitationDraft] = field(default_factory=dict, init=False)
    _verdicts: dict[int, tuple[float, bool]] = field(default_factory=dict, init=False)
    _tool_calls: dict[str, dict] = field(default_factory=dict, init=False)
    _title_task: asyncio.Task[str] | None = field(default=None, init=False)
    _suggest_task: asyncio.Task[list[str]] | None = field(default=None, init=False)

    async def __call__(self, stop: StopSignal) -> AsyncIterator[Event]:
        started = time.perf_counter()
        span = current_span()
        span.set(
            **{
                SpanAttributes.INPUT_VALUE: self.question,
                "workbooklm.session_id": str(self.session_id),
                "workbooklm.notebook_id": str(self.notebook_id),
            }
        )
        if self.titler is not None:
            self._title_task = asyncio.create_task(
                self.titler.title(self.question, notebook_id=self.notebook_id, usage=self.run.usage)
            )

        finished = False
        try:
            async for event in self._stream(stop, started, span):
                yield event
            finished = True
        except Exception:
            if self.answer_id is None:
                await _cancel(self._title_task)
                await record_usage(
                    self.session_factory,
                    self.run.usage.records,
                    user_id=self.user_id,
                    session_id=self.session_id,
                )
                self._report(started, span, "failed")
                raise
            log.warning("chat.after_answered_failed", exc_info=True)
            finished = True
        finally:
            if self._title_task is not None and not self._title_task.done():
                self._title_task.cancel()
            if not finished and self._suggest_task is not None:
                self._suggest_task.cancel()

        async for event in self._finish(stop, started, span):
            yield event

    async def _stream(
        self, stop: StopSignal, started: float, span: SpanHandle
    ) -> AsyncIterator[Event]:
        """The engine's events, with `answered` inserted once the answer is saved."""
        history_started = time.perf_counter()
        async with self.session_factory() as session:
            history = await ChatRepository(session).conversation(self.session_id, self.message_id)
        self.run.timings.history_ms = elapsed_ms(history_started)

        async for name, data in self.engine.answer(
            self.question,
            notebook_id=self.notebook_id,
            history=history,
            source_ids=self.source_ids,
            run=self.run,
        ):
            if name == EVENT_TOKEN:
                self._text.append(str(data.get("text", "")))
                if self.run.timings.ttft_ms is None:
                    self.run.timings.ttft_ms = elapsed_ms(started)
            elif name == EVENT_CITATION:
                draft = CitationDraft.of(Citation.model_validate(data))
                if draft.ordinal in self._citations:  # the scored copy of a pending citation
                    self._verdicts[draft.ordinal] = (draft.confidence, draft.verified)
                else:
                    self._citations[draft.ordinal] = draft
            elif name == EVENT_TOOL:
                self._record_tool(data)
            elif name == EVENT_STATUS and data.get("stage") == StatusStage.VERIFYING:
                # The text is final: save it now so scores never hold up `answered`.
                for event in await self._persist(stop, span):
                    yield event
            yield name, data
            if stop.requested:
                break

        if self.answer_id is None:
            for event in await self._persist(stop, span):
                yield event

    def _record_tool(self, data: dict) -> None:
        """Merge one `tool` event into its call's entry; a finished call stays finished."""
        previous = self._tool_calls.get(data["id"], {})
        merged = {**previous, **data}
        if previous.get("state", "running") != "running":
            merged["state"] = previous["state"]
        self._tool_calls[data["id"]] = merged

    def _saved_tool_calls(self) -> list[dict] | None:
        """The calls to store: one still running when the answer ended was stopped."""
        calls = [
            {**call, "state": "stopped"} if call.get("state") == "running" else call
            for call in self._tool_calls.values()
        ]
        return calls or None

    async def _persist(self, stop: StopSignal, span: SpanHandle) -> list[Event]:
        """Save the answer as it stands; return `answered` (and `title`) to announce it."""
        if self.answer_id is not None:
            return []
        started = time.perf_counter()
        text = "".join(self._text).strip()
        span.set(**{SpanAttributes.OUTPUT_VALUE: text})
        title = None
        if self._title_task is not None:
            generated = await _settle(self._title_task, TITLE_WAIT_SECONDS, "session_title")
            title = (generated or "").strip() or fallback_title(self.question)
        self.stopped = stop.requested

        async with self.session_factory() as session:
            chat_session = await session.get(ChatSession, self.session_id)
            answer = await ChatRepository(session).append_answer(
                chat_session,
                await session.get(ChatMessage, self.message_id),
                text,
                model_name=self.model_name,
                citations=list(self._citations.values()),
                retrieved_chunks=self.run.retrieved_chunks,
                tool_calls=self._saved_tool_calls(),
                stopped=self.stopped,
            )
            if chat_session.title is not None:
                title = None
            elif title is not None:
                chat_session.title = title
            await session.commit()
            self.answer_id = answer.id
        self.run.timings.persist_ms = elapsed_ms(started)

        if self.suggester is not None and not self.stopped and text:
            self._suggest_task = asyncio.create_task(
                self.suggester.suggest_followups(
                    self.question,
                    text,
                    self.run.passages,
                    notebook_id=self.notebook_id,
                    usage=self.run.usage,
                )
            )

        ids = {"session_id": str(self.session_id), "answer_id": str(self.answer_id)}
        events: list[Event] = [(EVENT_ANSWERED, ids)]
        if title is not None:
            events.append((EVENT_TITLE, {"session_id": ids["session_id"], "title": title}))
        return events

    async def _finish(
        self, stop: StopSignal, started: float, span: SpanHandle
    ) -> AsyncIterator[Event]:
        """Late citation scores, follow-up chips and the usage ledger, then `done`."""
        ids = {"session_id": str(self.session_id), "answer_id": str(self.answer_id)}
        if self._verdicts:
            await best_effort(
                self.session_factory,
                lambda s: ChatRepository(s).record_verdicts(self.answer_id, self._verdicts),
                "chat.citation.verdicts_write_failed",
                citations=len(self._verdicts),
                answer_id=ids["answer_id"],
            )

        if self._suggest_task is not None:
            if stop.requested:
                self._suggest_task.cancel()
            questions = await _settle(
                self._suggest_task, SUGGESTIONS_WAIT_SECONDS, "chat.suggestions"
            )
            questions = [q for q in questions or [] if isinstance(q, str) and q.strip()]
            if questions:
                await best_effort(
                    self.session_factory,
                    lambda s: ChatRepository(s).record_suggestions(self.answer_id, questions),
                    "chat.suggestions.write_failed",
                    answer_id=ids["answer_id"],
                )
                yield EVENT_SUGGESTIONS, {**ids, "questions": questions}

        await record_usage(
            self.session_factory,
            self.run.usage.records,
            user_id=self.user_id,
            session_id=self.session_id,
            answer_id=self.answer_id,
        )
        self._report(started, span, "stopped" if self.stopped else "answered")
        yield EVENT_DONE, {
            **ids,
            "generation_time_ms": int(round(self.run.timings.total_ms, 1)),
            "model_name": self.model_name,
            "chunks_used_count": len(self.run.retrieved_chunks or []),
            "stopped": self.stopped,
        }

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


async def _settle(task: Awaitable[Any], timeout: float, what: str) -> Any | None:
    """The task's result, or None when it failed, was cancelled or ran out of time."""
    try:
        return await asyncio.wait_for(task, timeout=timeout)
    except asyncio.CancelledError:
        if asyncio.current_task().cancelling():  # we are being cancelled, not just the task
            raise
        return None
    except Exception as exc:  # noqa: BLE001 - TimeoutError included
        log.warning(f"{what}.unavailable", error_type=type(exc).__name__)
        return None


async def _cancel(task: asyncio.Task | None) -> None:
    if task is not None and not task.done():
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
