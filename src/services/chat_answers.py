# /src/services/chat_answers.py
"""Turning a question into the event sequence a thread is made of.

Three things live here. `AnswerEngineProtocol` is the seam an engine implements — a
question in, `(event, payload)` pairs out; `RagAnswerEngine` (services/rag_answers.py)
is the real one, and `PlaceholderAnswerEngine` is the fallback the API boots with
when no chat model could be built, so a stack with no API key still runs.

`build_producer` is the other half: it wraps an engine so that the run also *reads*
the conversation so far and *writes* the answer down. That belongs here rather than
in the runner, which must stay ignorant of what an answer is, and rather than in the
route, which is finished long before the run is.
"""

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

# A factory for a session of the run's own. The request's session is closed the
# moment the response is sent, and the run outlives the response by design — reusing
# it would be a use-after-close on the first token.
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]

# How long the run waits for the title once the answer is finished. The title call
# started with the answer and is a few output tokens, so it is almost always done by
# now; a provider that is slow for this one call must not hold `done` hostage.
TITLE_WAIT_SECONDS = 10.0
# How long `done` waits for the follow-up chips. They start once the text is final
# and run beside citation verification, so they are usually ready when it is; a
# slow call loses the chips, never the `done`.
SUGGESTIONS_WAIT_SECONDS = 15.0


@dataclass
class AnswerRun:
    """The scratch pad one run and its producer share, beside the event stream.

    Some of what an answer produces is not an event. `retrieved_chunks` is the
    diagnostic snapshot of what retrieval found (D34): it is written to the message
    row, never sent to the client, and inventing a private event name to carry it
    would put it on the wire for every reader to ignore. The engine fills this in;
    `build_producer` reads it once, after the last event.

    `usage` is where every LLM call this answer makes is recorded — the engine hands
    it to the `LLMClient`s it builds, the titler records into it too — so that
    `build_producer` can write the whole answer's bill to `llm_calls` in one batch,
    linked to the message it produced (§8.3).

    `timings` is the answer's latency breakdown: the engine records retrieval and
    generation into it, `build_producer` the rest, and logs it once per answer.

    `passages` is the text of the chunks generation read — what the follow-up
    suggester grounds its questions in. Held in memory only: the snapshot above
    deliberately stores ids, not text (D34).
    """

    retrieved_chunks: list[dict] | None = None
    passages: list[str] = field(default_factory=list)
    usage: ListUsageSink = field(default_factory=ListUsageSink)
    timings: AnswerTimings = field(default_factory=AnswerTimings)


class AnswerEngineProtocol(Protocol):
    """Produces one answer as a stream of events.

    Yields `token` and `citation` events, and may yield `status`. It does **not**
    yield `done` — that is written by `build_producer`, which is the only thing that
    knows the message id, because it is what persisted the message.

    Everything past `question` is keyword-only and optional, which is what lets a
    scripted test engine declare `**kwargs` and ignore all of it: `notebook_id`
    (which notebook to retrieve from), `history` (the conversation so far, as
    `rag/` types), `source_ids` (a subset of the notebook's sources) and `run` (the
    `AnswerRun` above).
    """

    def answer(self, question: str, **kwargs: object) -> AsyncIterator[tuple[str, dict]]: ...


class SessionTitlerProtocol(Protocol):
    """Names a session from its first question. Must not raise for a model failure —
    degrade to a worse title instead; `build_producer` still guards against it."""

    async def title(
        self,
        question: str,
        *,
        notebook_id: uuid.UUID | None = None,
        usage: UsageSink | None = None,
    ) -> str: ...


class FollowupSuggesterProtocol(Protocol):
    """Offers questions to ask after an answer. Must not raise for a model failure —
    return `[]`; `build_producer` still guards against it."""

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
    """The question itself, cut to fit. No model: the titler for a stack without one,
    and what a test app gets when it installs no titler of its own."""

    async def title(self, question: str, **_: object) -> str:
        return fallback_title(question)


class PlaceholderAnswerEngine:
    """A stand-in that echoes the question back, one word at a time.

    Deliberately not a mock of a model: it emits the real event shapes, so the
    gateway, the SSE contract and the persistence path are all exercised for real.
    It is what `api/app.py` falls back to when the configured chat model cannot be
    constructed — a missing API key makes chat useless, not the whole API, and the
    log line at startup says which it is.
    """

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
    """Wrap an engine so the finished answer is persisted and `done` carries its id.

    `message_id` is the question being answered — committed by the route before the
    run starts. A retry passes the id of a question that already has answers, and
    everything below is the same code path: the answer becomes another variant of
    that question and the session's pointer moves to it.

    The answer is written *after* the last token and before `done`, so the id in
    `done` always names a row a client can immediately fetch. A client that reloads
    mid-answer sees the question and no answer yet, which is the truth.

    "After the last token" is the moment the engine says the text is final — its
    `status: verifying`, or the end of its stream — not the end of the run. The
    citations are saved then, unscored, and `answered` is sent: the answer is on
    screen, in the database, and in the next question's history, so the user can ask
    it while the verifier is still scoring. Each `citation_verified` that follows is
    forwarded as it lands and the scores are written in one update before `done`.
    Saving before verification rather than after is the point: a client that
    unlocked on `answered` and asked again at once must find this answer in the
    history its next run reads.

    The conversation is read here too, in the run's own session, rather than handed
    over by the route: the route's session is closed by the time the first token is
    generated. What is read is the branch *up to this question* — not the session's
    active branch, which on a retry still ends in the answer being retried, and
    handing the model its own previous attempt turns a retry into an edit.

    With a `titler` (the route passes one only until a session has an answer), the
    title is generated concurrently with the answer, written in the same commit as
    the answer, and sent as a `title` event right after `answered` (D37).

    With a `suggester`, follow-up questions are generated from the saved text once it
    is final — beside citation verification, so they add no wait of their own — then
    written onto the answer and sent as one `suggestions` event before `done`. A
    stopped or empty answer gets none: its text is not the answer the user wanted to
    follow up on.

    Every LLM call the run makes is written to the `llm_calls` ledger once the
    answer is committed, linked to that answer and to `user_id` (§8.3) — so a retry
    is its own line in the bill. A run that fails still writes the calls it made —
    they were billed — without an answer.
    """

    async def produce(stop: StopSignal) -> AsyncIterator[tuple[str, dict]]:
        started = time.perf_counter()
        # `ChatRunner`'s `chat.answer`, captured now while it is still the current
        # span: the question and the final text are known only here, and they are
        # what Phoenix lists a trace by (see `SpanHandle`).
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
        # Started now, beside the answer, so it costs the user no waiting: by the
        # time the last token is out, a six-word title has long been written.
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
        # Set once the run reaches its normal ending, including a failure after
        # `answered` that is logged and swallowed. Anything else leaving the `try` —
        # cancellation above all — must not leave the suggestion call running on.
        finished = False

        async def persist() -> list[tuple[str, dict]]:
            """Save the answer as it stands; return the events that announce it."""
            nonlocal answer_id, title, stopped, suggest_task
            persist_started = time.perf_counter()
            root_span.set(**{SpanAttributes.OUTPUT_VALUE: "".join(text_parts).strip()})
            settled = await _settle_title(title_task, question) if title_task else None
            # Read once, here: Stop pressed while citations are being scored ends
            # the run early but did not cut the text short, and `done` must agree
            # with the row about which of the two happened.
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
                # Only into an empty slot: a rename that landed while the answer was
                # streaming is the user's choice and outranks the generated one.
                if settled is not None and chat_session.title is None:
                    chat_session.title = settled
                    title = settled
                await session.commit()
                answer_id = answer.id
            # Title wait included: an unsettled title holds up `answered` too.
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
                    # The engine's promise that text and citations are final.
                    for announcement in await persist():
                        yield announcement
                yield event, data
                # Checked after yielding, not before: whatever the engine produced is
                # already the user's, so it is published first and kept below. Stopping
                # then falls through to the same persistence path a finished answer
                # takes — Stop is an early ending, not a failure.
                if stop.requested:
                    break

            if answer_id is None:
                for announcement in await persist():
                    yield announcement
            finished = True
        except Exception:
            if answer_id is None:
                # The title call is part of this answer's bill; let it land in the
                # sink (a cancelled call is recorded too) before the partial bill is
                # written.
                if title_task is not None and not title_task.done():
                    title_task.cancel()
                    await asyncio.gather(title_task, return_exceptions=True)
                await _record_usage(
                    session_factory, run.usage.records, user_id=user_id, session_id=session_id
                )
                # Failures belong in the budget too: a p95 computed over the
                # answers that finished hides the ones that timed out.
                _report_timings(
                    run.timings,
                    started,
                    root_span,
                    outcome="failed",
                    session_id=session_id,
                    notebook_id=notebook_id,
                )
                raise
            # The answer is saved and the client was told so. Whatever failed after
            # that could only cost citation scores, and turning it into `error` would
            # contradict the `answered` the client already acted on.
            log.warning("chat.after_answered_failed", exc_info=True)
            finished = True
        finally:
            # A run cancelled mid-answer must not leave the title call running on.
            if title_task is not None and not title_task.done():
                title_task.cancel()
            if not finished and suggest_task is not None and not suggest_task.done():
                suggest_task.cancel()

        # Scores first: they are ready now, and a reload during the chips' wait must
        # already find them — the wait belongs to the chips, not to the citations.
        await _record_verdicts(session_factory, answer_id, verdicts)
        if suggest_task is not None:
            # Stop pressed while citations were being scored: the user asked for the
            # run to end, and chips are not worth making them wait for.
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

        # After the answer's own commit, in a transaction of its own: accounting that
        # fails must cost one ledger batch, never the answer the user already read.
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
            # What generation actually read, not how many chunks got cited: the
            # number answers "how much evidence was behind this?", and an answer
            # that cited two of ten sources still stood on ten.
            "chunks_used_count": len(run.retrieved_chunks or []),
            # `done`, not `error`: the answer ended the way the user asked it to, and
            # the message id below names a row they can read back.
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
    """Close the clock and publish the breakdown: one log line, and the root span.

    One line per answer carrying every stage, rather than a line per stage: p50 and
    p95 of any stage are then one query over one event name, and the stages of an
    answer can never be split across log shipping batches.

    On the root span as well, so Phoenix can sort traces by any stage (`SpanHandle`
    drops the `None`s, which an OpenTelemetry attribute cannot hold).
    """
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
    """Write the citation scores that arrived after the answer was saved. Never raises.

    Its own transaction for the reason `_record_usage` has one: the answer is
    committed and the client has it, so a failure here costs checkmarks, which the
    rows already read as "unverified" — not the answer.
    """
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
    """Batch-insert one answer's usage into `llm_calls`. Never raises (§8.3).

    `session_id` is always known, even when `answer_id` is not (a failed run), so
    per-chat usage covers every call the chat made.
    """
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
        # Our own cancel (Stop); a cancel of the run itself arrives at the next await.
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
    """The generated title, or the question cut to fit when it cannot be had in time.

    A titler is asked not to raise, but a title is decoration: nothing it does —
    raising, hanging — may cost the answer its `done`.
    """
    try:
        title = await asyncio.wait_for(task, timeout=TITLE_WAIT_SECONDS)
    except Exception as exc:  # noqa: BLE001 - TimeoutError included, see above
        log.warning("session_title.unavailable", error_type=type(exc).__name__)
        return fallback_title(question)
    return title.strip() or fallback_title(question)


async def _history(
    session: AsyncSession, session_id: uuid.UUID, message_id: uuid.UUID
) -> list[ChatTurn]:
    """The conversation leading up to this question, as `rag/` types, newest turn last.

    The mapping from ORM rows to `ChatTurn` happens here because it has to happen
    somewhere outside `rag/` (constraint 5: no ORM object crosses the boundary), and
    this is the caller that owns the session the rows came from.

    The branch is taken from the question's own parent, not from the session's
    pointer. On a first answer the two agree. On a **retry** they do not: the pointer
    still names the answer being retried, and feeding the model its own previous
    attempt makes the retry an edit of it rather than a fresh attempt at the
    question. Everything hanging off the answer being retried is likewise out of
    scope — it belongs to the other branch.

    An answer stopped before its first token is dropped with its question: an empty
    assistant line is noise, and the condenser reads it as a question nobody answered.
    """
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
    """Null out `source_id`s that no longer exist, instead of losing the answer.

    `chat_citation_chunks.source_id` is a real foreign key, so an id the engine
    reports but Postgres does not have — a source deleted while the answer was being
    written, or an engine bug — would fail the insert and take the whole transcript
    with it, *after* the user already watched the tokens arrive. A citation without a
    clickable source is a small loss; an answer that vanishes after being read is not.

    One query per answer, not per citation.
    """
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
    """A `citation` event as the row it becomes.

    The table records one source per chunk, because a claim can rest on chunks from
    two different documents. An engine that knows which is which says so in
    `source_ids`, parallel to `source_chunk_ids`; one that does not sends only the
    singular `source_id` of the documented contract (architecture.md §7.2), and every
    chunk in the citation is attributed to it.

    A `source_ids` shorter than `source_chunk_ids` falls back per chunk rather than
    being rejected: the citation is still worth storing, and the chunk id — the part
    that names the passage — is the one that came from the engine's own data.
    """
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
