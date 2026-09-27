# /src/services/chat_answers.py

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from typing import Protocol

import structlog
from openinference.semconv.trace import SpanAttributes
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from common.tracing import SpanHandle, current_span
from models.chat import ChatMessage, ChatSession
from models.source import Source
from rag.generation.titler import fallback_title
from rag.schemas import ChatTurn, StatusStage
from repo.chat import ChatRepository, CitationDraft
from repo.llm_calls import LlmCallRepository
from services.answer_timings import AnswerTimings, elapsed_ms
from services.chat_runner import AnswerProducer, StopSignal
from services.chat_stream import (
    EVENT_ANSWERED,
    EVENT_CITATION,
    EVENT_CITATION_VERIFIED,
    EVENT_DONE,
    EVENT_STATUS,
    EVENT_SUGGESTIONS,
    EVENT_TITLE,
    EVENT_TOKEN,
)
from services.llm.schemas import LLMUsage
from services.llm.usage import ListUsageSink, UsageSink

log = structlog.get_logger(__name__)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]

TITLE_WAIT_SECONDS = 10.0
SUGGESTIONS_WAIT_SECONDS = 15.0


@dataclass
class AnswerRun:
    """The scratch pad one run and its producer share, beside the event stream."""

    retrieved_chunks: list[dict] | None = None
    passages: list[str] = field(default_factory=list)
    usage: ListUsageSink = field(default_factory=ListUsageSink)
    timings: AnswerTimings = field(default_factory=AnswerTimings)


class AnswerEngineProtocol(Protocol):
    """Produces one answer as a stream of events."""

    def answer(self, question: str, **kwargs: object) -> AsyncIterator[tuple[str, dict]]: ...


class SessionTitlerProtocol(Protocol):
    """Names a session from its first question. Must not raise for a model failure —"""

    async def title(
        self,
        question: str,
        *,
        notebook_id: uuid.UUID | None = None,
        usage: UsageSink | None = None,
    ) -> str: ...


class FollowupSuggesterProtocol(Protocol):
    """Offers questions to ask after an answer. Must not raise for a model failure —"""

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
    """The question itself, cut to fit. No model: the titler for a stack without one,"""

    async def title(self, question: str, **_: object) -> str:
        return fallback_title(question)


class PlaceholderAnswerEngine:
    """A stand-in that echoes the question back, one word at a time."""

    async def answer(self, question: str, **_: object) -> AsyncIterator[tuple[str, dict]]:
        yield EVENT_STATUS, {"stage": "generating"}
        for word in f"You asked: {question}".split():
            yield EVENT_TOKEN, {"text": f"{word} "}

    async def title(self, question: str, **_: object) -> str:
        return fallback_title(question)


def build_producer(
    *,
    engine: AnswerEngineProtocol,
    session_factory: SessionFactory,
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    question: str,
    notebook_id: uuid.UUID | None = None,
    source_ids: Sequence[uuid.UUID] | None = None,
    model_name: str | None = None,
    titler: SessionTitlerProtocol | None = None,
    suggester: FollowupSuggesterProtocol | None = None,
    user_id: uuid.UUID | None = None,
) -> AnswerProducer:
    """Wrap an engine so the finished answer is persisted and `done` carries its id."""

    async def produce(stop: StopSignal) -> AsyncIterator[tuple[str, dict]]:
        started = time.perf_counter()
        root_span = current_span()
        root_span.set(
            **{
                SpanAttributes.INPUT_VALUE: question,
                "workbooklm.session_id": str(session_id),
                "workbooklm.notebook_id": str(notebook_id),
            }
        )
        text_parts: list[str] = []
        citations: list[CitationDraft] = []
        verdicts: dict[int, tuple[float, bool]] = {}
        run = AnswerRun()
        title_task = (
            asyncio.create_task(
                titler.title(question, notebook_id=notebook_id, usage=run.usage)
            )
            if titler is not None
            else None
        )
        answer_id: uuid.UUID | None = None
        title: str | None = None
        stopped = False
        suggest_task: asyncio.Task[list[str]] | None = None
        finished = False

        async def persist() -> list[tuple[str, dict]]:
            """Save the answer as it stands; return the events that announce it."""
            nonlocal answer_id, title, stopped, suggest_task
            persist_started = time.perf_counter()
            root_span.set(**{SpanAttributes.OUTPUT_VALUE: "".join(text_parts).strip()})
            settled = await _settle_title(title_task, question) if title_task else None
            stopped = stop.requested
            async with session_factory() as session:
                repo = ChatRepository(session)
                drafts = await _drop_unknown_sources(session, citations)
                chat_session = await session.get(ChatSession, session_id)
                message = await session.get(ChatMessage, message_id)
                answer = await repo.append_answer(
                    chat_session,
                    message,
                    "".join(text_parts).strip(),
                    model_name=model_name,
                    citations=drafts,
                    retrieved_chunks=run.retrieved_chunks,
                    stopped=stopped,
                )
                if settled is not None and chat_session.title is None:
                    chat_session.title = settled
                    title = settled
                await session.commit()
                answer_id = answer.id
            run.timings.persist_ms = elapsed_ms(persist_started)

            answer_text = "".join(text_parts).strip()
            if suggester is not None and not stopped and answer_text:
                suggest_task = asyncio.create_task(
                    suggester.suggest_followups(
                        question,
                        answer_text,
                        run.passages,
                        notebook_id=notebook_id,
                        usage=run.usage,
                    )
                )

            announced = [
                (EVENT_ANSWERED, {"session_id": str(session_id), "answer_id": str(answer_id)})
            ]
            if title is not None:
                announced.append(
                    (EVENT_TITLE, {"session_id": str(session_id), "title": title})
                )
            return announced

        try:
            history_started = time.perf_counter()
            async with session_factory() as session:
                history = await _history(session, session_id, message_id)
            run.timings.history_ms = elapsed_ms(history_started)

            async for event, data in engine.answer(
                question,
                notebook_id=notebook_id,
                history=history,
                source_ids=source_ids,
                run=run,
            ):
                if event == EVENT_TOKEN:
                    text_parts.append(str(data.get("text", "")))
                    if run.timings.ttft_ms is None:
                        run.timings.ttft_ms = elapsed_ms(started)
                elif event == EVENT_CITATION:
                    citations.append(_to_draft(data))
                elif event == EVENT_CITATION_VERIFIED:
                    draft = _to_draft(data)
                    verdicts[draft.ordinal] = (draft.confidence, draft.verified)
                elif (
                    event == EVENT_STATUS
                    and data.get("stage") == StatusStage.VERIFYING
                    and answer_id is None
                ):
                    for announcement in await persist():
                        yield announcement
                yield event, data
                if stop.requested:
                    break

            if answer_id is None:
                for announcement in await persist():
                    yield announcement
            finished = True
        except Exception:
            if answer_id is None:
                if title_task is not None and not title_task.done():
                    title_task.cancel()
                    await asyncio.gather(title_task, return_exceptions=True)
                await _record_usage(
                    session_factory, run.usage.records, user_id=user_id, session_id=session_id
                )
                _report_timings(
                    run.timings,
                    started,
                    root_span,
                    outcome="failed",
                    session_id=session_id,
                    notebook_id=notebook_id,
                )
                raise
            log.warning("chat.after_answered_failed", exc_info=True)
            finished = True
        finally:
            if title_task is not None and not title_task.done():
                title_task.cancel()
            if not finished and suggest_task is not None and not suggest_task.done():
                suggest_task.cancel()

        await _record_verdicts(session_factory, answer_id, verdicts)
        if suggest_task is not None:
            if stop.requested and not suggest_task.done():
                suggest_task.cancel()
            suggestions = await _settle_suggestions(suggest_task)
            if suggestions:
                await _record_suggestions(session_factory, answer_id, suggestions)
                yield EVENT_SUGGESTIONS, {
                    "session_id": str(session_id),
                    "answer_id": str(answer_id),
                    "questions": suggestions,
                }

        await _record_usage(
            session_factory,
            run.usage.records,
            user_id=user_id,
            session_id=session_id,
            answer_id=answer_id,
        )

        _report_timings(
            run.timings,
            started,
            root_span,
            outcome="stopped" if stopped else "answered",
            session_id=session_id,
            notebook_id=notebook_id,
        )
        yield EVENT_DONE, {
            "session_id": str(session_id),
            "answer_id": str(answer_id),
            "generation_time_ms": int(run.timings.total_ms),
            "model_name": model_name,
            "chunks_used_count": len(run.retrieved_chunks or []),
            "stopped": stopped,
        }

    return produce


def _report_timings(
    timings: AnswerTimings,
    started: float,
    span: SpanHandle,
    *,
    outcome: str,
    session_id: uuid.UUID,
    notebook_id: uuid.UUID | None,
) -> None:
    """Close the clock and publish the breakdown: one log line, and the root span."""
    timings.total_ms = elapsed_ms(started)
    fields = timings.fields()
    log.info(
        "chat.answer.timings",
        outcome=outcome,
        session_id=str(session_id),
        notebook_id=str(notebook_id) if notebook_id is not None else None,
        **fields,
    )
    span.set(**{f"workbooklm.latency.{name}": value for name, value in fields.items()})


async def _record_verdicts(
    session_factory: SessionFactory,
    answer_id: uuid.UUID,
    verdicts: dict[int, tuple[float, bool]],
) -> None:
    """Write the citation scores that arrived after the answer was saved. Never raises."""
    if not verdicts:
        return
    try:
        async with session_factory() as session:
            await ChatRepository(session).record_verdicts(answer_id, verdicts)
            await session.commit()
    except Exception as exc:  # noqa: BLE001 - see above
        log.warning(
            "chat.citation.verdicts_write_failed",
            error_type=type(exc).__name__,
            citations=len(verdicts),
            answer_id=str(answer_id),
        )


async def _record_usage(
    session_factory: SessionFactory,
    records: list[LLMUsage],
    *,
    user_id: uuid.UUID | None,
    session_id: uuid.UUID,
    answer_id: uuid.UUID | None = None,
) -> None:
    """Batch-insert one answer's usage into `llm_calls`. Never raises (§8.3)."""
    if not records:
        return
    try:
        async with session_factory() as session:
            await LlmCallRepository(session).add_many(
                list(records), user_id=user_id, session_id=session_id, answer_id=answer_id
            )
            await session.commit()
    except Exception as exc:  # noqa: BLE001 - a lost ledger batch must not fail the run
        log.warning(
            "llm_calls.write_failed",
            error_type=type(exc).__name__,
            calls=len(records),
            answer_id=str(answer_id) if answer_id else None,
        )


async def _settle_suggestions(task: "asyncio.Task[list[str]]") -> list[str]:
    """The follow-up questions, or none when they cannot be had in time. Never raises."""
    try:
        questions = await asyncio.wait_for(task, timeout=SUGGESTIONS_WAIT_SECONDS)
    except asyncio.CancelledError:
        return []
    except Exception as exc:  # noqa: BLE001 - TimeoutError included
        log.warning("chat.suggestions.unavailable", error_type=type(exc).__name__)
        return []
    return [q for q in questions if isinstance(q, str) and q.strip()]


async def _record_suggestions(
    session_factory: SessionFactory, answer_id: uuid.UUID, questions: list[str]
) -> None:
    """Write the chips onto the saved answer. Never raises, like `_record_verdicts`."""
    try:
        async with session_factory() as session:
            await ChatRepository(session).record_suggestions(answer_id, questions)
            await session.commit()
    except Exception as exc:  # noqa: BLE001 - chips lost, answer kept
        log.warning(
            "chat.suggestions.write_failed",
            error_type=type(exc).__name__,
            answer_id=str(answer_id),
        )


async def _settle_title(task: "asyncio.Task[str]", question: str) -> str:
    """The generated title, or the question cut to fit when it cannot be had in time."""
    try:
        title = await asyncio.wait_for(task, timeout=TITLE_WAIT_SECONDS)
    except Exception as exc:  # noqa: BLE001 - TimeoutError included, see above
        log.warning("session_title.unavailable", error_type=type(exc).__name__)
        return fallback_title(question)
    return title.strip() or fallback_title(question)


async def _history(
    session: AsyncSession, session_id: uuid.UUID, message_id: uuid.UUID
) -> list[ChatTurn]:
    """The conversation leading up to this question, as `rag/` types, newest turn last."""
    repo = ChatRepository(session)
    message = await session.get(ChatMessage, message_id)
    if message is None:  # pragma: no cover - the route committed it
        return []
    turns: list[ChatTurn] = []
    for turn in await repo.branch_to(session_id, message.parent_answer_id):
        if turn.answer is None or not turn.answer.content.strip():
            continue
        turns += [
            ChatTurn(role="user", content=turn.question.content),
            ChatTurn(role="assistant", content=turn.answer.content),
        ]
    return turns


async def _drop_unknown_sources(
    session: AsyncSession, citations: list[CitationDraft]
) -> list[CitationDraft]:
    """Null out `source_id`s that no longer exist, instead of losing the answer."""
    wanted = {source_id for draft in citations for _, source_id in draft.chunks if source_id}
    if not wanted:
        return citations

    rows = await session.execute(select(Source.id).where(Source.id.in_(wanted)))
    known = set(rows.scalars().all())
    missing = wanted - known
    if not missing:
        return citations

    log.warning("chat.citation.unknown_source", count=len(missing))
    return [
        replace(
            draft,
            chunks=[
                (chunk_id, source_id if source_id in known else None)
                for chunk_id, source_id in draft.chunks
            ],
        )
        for draft in citations
    ]


def _to_draft(data: dict) -> CitationDraft:
    """A `citation` event as the row it becomes."""
    fallback = _as_uuid(data.get("source_id"))
    sources = [_as_uuid(source_id) for source_id in data.get("source_ids", [])]
    chunk_ids = [uuid.UUID(chunk_id) for chunk_id in data.get("source_chunk_ids", [])]
    return CitationDraft(
        ordinal=int(data["index"]),
        claim=str(data["claim"]),
        confidence=float(data.get("confidence", 0.0)),
        verified=bool(data.get("verified", False)),
        chunks=[
            (chunk_id, sources[position] if position < len(sources) else fallback)
            for position, chunk_id in enumerate(chunk_ids)
        ],
    )


def _as_uuid(value: object) -> uuid.UUID | None:
    return uuid.UUID(str(value)) if value else None
