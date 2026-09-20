# /src/services/chat_answers.py
"""Turning a question into the event sequence a thread is made of.

Two things live here. `AnswerEngineProtocol` is the seam generation will implement —
a question in, `(event, payload)` pairs out — and `PlaceholderAnswerEngine` stands in
until `GenerationService` exists, so the gateway can be built, tested and run end to
end without pretending a model is wired up.

`build_producer` is the other half: it wraps an engine so that the run also *writes*
the answer down. That belongs here rather than in the runner, which must stay
ignorant of what an answer is, and rather than in the route, which is finished long
before the run is.
"""

import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import replace
from typing import Protocol

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.chat import ChatSession
from models.source import Source
from repo.chat import ChatRepository, CitationDraft
from services.chat_runner import AnswerProducer, StopSignal
from services.chat_stream import EVENT_CITATION, EVENT_DONE, EVENT_STATUS, EVENT_TOKEN

log = structlog.get_logger(__name__)

# A factory for a session of the run's own. The request's session is closed the
# moment the response is sent, and the run outlives the response by design — reusing
# it would be a use-after-close on the first token.
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


class AnswerEngineProtocol(Protocol):
    """Produces one answer as a stream of events.

    Yields `token` and `citation` events, and may yield `status`. It does **not**
    yield `done` — that is written by `build_producer`, which is the only thing that
    knows the message id, because it is what persisted the message.
    """

    def answer(self, question: str, **kwargs: object) -> AsyncIterator[tuple[str, dict]]: ...


class PlaceholderAnswerEngine:
    """A stand-in that echoes the question back, one word at a time.

    Deliberately not a mock of a model: it emits the real event shapes, so the
    gateway, the SSE contract and the persistence path are all exercised for real
    while `rag/generation/` is still empty. Replacing it is one line in
    `dependencies.py` the day `GenerationService` lands.
    """

    async def answer(self, question: str, **_: object) -> AsyncIterator[tuple[str, dict]]:
        yield EVENT_STATUS, {"stage": "generating"}
        for word in f"You asked: {question}".split():
            yield EVENT_TOKEN, {"text": f"{word} "}


def build_producer(
    *,
    engine: AnswerEngineProtocol,
    session_factory: SessionFactory,
    session_id: uuid.UUID,
    question: str,
    model_name: str | None = None,
) -> AnswerProducer:
    """Wrap an engine so the finished answer is persisted and `done` carries its id.

    The message is written *after* the last token and before `done`, so the id in
    `done` always names a row a client can immediately fetch. A client that reloads
    mid-answer sees the question and no answer yet, which is the truth.
    """

    async def produce(stop: StopSignal) -> AsyncIterator[tuple[str, dict]]:
        started = time.perf_counter()
        text_parts: list[str] = []
        citations: list[CitationDraft] = []

        async for event, data in engine.answer(question):
            if event == EVENT_TOKEN:
                text_parts.append(str(data.get("text", "")))
            elif event == EVENT_CITATION:
                citations.append(_to_draft(data))
            yield event, data
            # Checked after yielding, not before: whatever the engine produced is
            # already the user's, so it is published first and kept below. Stopping
            # then falls through to the same persistence path a finished answer
            # takes — Stop is an early ending, not a failure.
            if stop.requested:
                break

        async with session_factory() as session:
            repo = ChatRepository(session)
            citations = await _drop_unknown_sources(session, citations)
            chat_session = await session.get(ChatSession, session_id)
            message = await repo.append_assistant_message(
                chat_session,
                "".join(text_parts).strip(),
                model_name=model_name,
                citations=citations,
                stopped=stop.requested,
            )
            await session.commit()
            message_id = message.id

        yield EVENT_DONE, {
            "session_id": str(session_id),
            "message_id": str(message_id),
            "generation_time_ms": int((time.perf_counter() - started) * 1000),
            "model_name": model_name,
            "chunks_used_count": sum(len(citation.chunks) for citation in citations),
            # `done`, not `error`: the answer ended the way the user asked it to, and
            # the message id below names a row they can read back.
            "stopped": stop.requested,
        }

    return produce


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

    The wire format carries one `source_id` for the whole citation (architecture.md
    §7.2) while the table records one per chunk, because a claim can rest on chunks
    from two different documents. Until the engine says otherwise, every chunk in one
    citation shares the event's source.
    """
    source_id = data.get("source_id")
    source = uuid.UUID(source_id) if source_id else None
    return CitationDraft(
        ordinal=int(data["index"]),
        claim=str(data["claim"]),
        confidence=float(data.get("confidence", 0.0)),
        verified=bool(data.get("verified", False)),
        chunks=[(uuid.UUID(chunk_id), source) for chunk_id in data.get("source_chunk_ids", [])],
    )
