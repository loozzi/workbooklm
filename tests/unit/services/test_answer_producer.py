# /tests/unit/services/test_answer_producer.py
"""What `AnswerJob` does around an engine: read the conversation, write the answer.

The engine is a scripted fake — what is under test is the run's own bookkeeping, not
what a model says. The database is the real in-memory one, because the two things
worth proving here are both about rows: that the engine is handed the conversation
as it actually stands, and that everything the answer produced survives the run.
"""

import contextlib
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from structlog.testing import capture_logs

from models.chat import ChatCitation, ChatSession
from models.llm_call import LlmCall, LlmCallStatus
from models.notebook import Notebook
from models.source import Source, SourceStatus, SourceType
from models.user import User
from repo.chat import ChatRepository
from repo.llm_calls import LlmCallRepository
from services.chat_answers import AnswerJob
from services.chat_runner import StopSignal
from services.llm.schemas import LLMUsage

NOTEBOOK_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")


class VerifyingEngine:
    """The real engine's shape with verification on: a pending citation, the
    `verifying` promise, then the score — and a hook to look at the database at the
    moment the producer has told the client the answer is final."""

    def __init__(self, sources: list, *, fail_after_verifying: bool = False):
        self._source = str(sources[0].id)
        self._fail = fail_after_verifying

    def _citation(self, **extra) -> dict:
        return {
            "index": 1,
            "claim": "It says so.",
            "source_chunk_ids": [str(uuid.UUID(int=1))],
            "source_ids": [self._source],
            **extra,
        }

    async def answer(self, question: str, **_) -> AsyncIterator[tuple[str, dict]]:
        yield "token", {"text": "An answer [1]."}
        yield "citation", self._citation(confidence=0.0, verified=False, pending=True)
        yield "status", {"stage": "verifying"}
        if self._fail:
            raise RuntimeError("scoring blew up")
        yield "citation", self._citation(confidence=0.93, verified=True, pending=False)


class RecordingEngine:
    """Remembers what it was handed, emits one token and one citation."""

    def __init__(self, citation: dict | None = None, snapshot: list[dict] | None = None):
        self._citation = citation
        self._snapshot = snapshot
        self.seen: dict = {}

    async def answer(self, question: str, **kwargs) -> AsyncIterator[tuple[str, dict]]:
        self.seen = {"question": question, **kwargs}
        run = kwargs.get("run")
        if run is not None and self._snapshot is not None:
            run.retrieved_chunks = self._snapshot
        yield "token", {"text": "An answer."}
        if self._citation is not None:
            yield "citation", self._citation


@pytest.fixture
async def notebook(session: AsyncSession) -> Notebook:
    user = User(email=f"{uuid.uuid4().hex}@example.com", firebase_uid=uuid.uuid4().hex)
    session.add(user)
    await session.flush()
    notebook = Notebook(user_id=user.id, name="Notebook")
    session.add(notebook)
    await session.commit()
    return notebook


@pytest.fixture
async def sources(session: AsyncSession, notebook: Notebook) -> list[Source]:
    rows = [
        Source(
            notebook_id=notebook.id,
            filename=f"paper-{i}.pdf",
            source_type=SourceType.PDF,
            status=SourceStatus.PROCESSED,
            content_hash=uuid.uuid4().hex * 2,
            file_size_bytes=10,
            storage_key=f"{notebook.id}/{uuid.uuid4()}/paper-{i}.pdf",
        )
        for i in range(2)
    ]
    session.add_all(rows)
    await session.commit()
    return rows


@pytest.fixture
def session_factory(engine: AsyncEngine):
    """A factory, not the request's session: the run outlives the request."""
    maker = async_sessionmaker(engine, expire_on_commit=False)

    @contextlib.asynccontextmanager
    async def factory() -> AsyncIterator[AsyncSession]:
        async with maker() as new_session:
            yield new_session

    return factory


async def run(producer) -> list[tuple[str, dict]]:
    return [event async for event in producer(StopSignal())]


async def ask(repo: ChatRepository, chat_session: ChatSession, text: str):
    """A question on the active branch, the way the route commits one."""
    return await repo.append_question(
        chat_session, text, parent_answer_id=chat_session.active_answer_id
    )


async def answered(repo: ChatRepository, chat_session: ChatSession, question: str, text: str, **kw):
    """One full exchange: the question, then an answer that becomes active."""
    message = await ask(repo, chat_session, question)
    return await repo.append_answer(chat_session, message, text, **kw)


async def a_conversation(session: AsyncSession, notebook: Notebook, question: str):
    """A session with one answered turn behind it, then `question` asked.

    Returns the session and the pending question, because `AnswerJob` now takes
    the id of the question it is answering — the same argument a retry passes, which
    is what makes the two one code path.
    """
    repo = ChatRepository(session)
    chat_session = await repo.create_session(notebook.id)
    await answered(repo, chat_session, "What is RRF?", "Reciprocal rank fusion.")
    message = await ask(repo, chat_session, question)
    await session.commit()
    return chat_session, message


# ── what the engine is handed ────────────────────────────────────────────────


async def test_the_engine_receives_the_notebook_and_the_conversation(
    session: AsyncSession, notebook: Notebook, session_factory
):
    chat_session, message = await a_conversation(session, notebook, "and the second one?")
    engine = RecordingEngine()

    await run(
        AnswerJob(
            engine=engine,
            session_factory=session_factory,
            session_id=chat_session.id,
            message_id=message.id,
            question="and the second one?",
            notebook_id=notebook.id,
        )
    )

    assert engine.seen["notebook_id"] == notebook.id
    assert [turn.role for turn in engine.seen["history"]] == ["user", "assistant"]
    assert engine.seen["history"][0].content == "What is RRF?"


async def test_the_question_being_answered_is_not_repeated_in_the_history(
    session: AsyncSession, notebook: Notebook, session_factory
):
    """The route commits the question before the run starts, so it is already a row.

    Left in, the condenser would be asked to resolve a follow-up against a
    transcript whose last line is that same follow-up.
    """
    chat_session, message = await a_conversation(session, notebook, "and the second one?")
    engine = RecordingEngine()

    await run(
        AnswerJob(
            engine=engine,
            session_factory=session_factory,
            session_id=chat_session.id,
            message_id=message.id,
            question="and the second one?",
            notebook_id=notebook.id,
        )
    )

    assert all(turn.content != "and the second one?" for turn in engine.seen["history"])


async def test_the_first_question_of_a_conversation_has_an_empty_history(
    session: AsyncSession, notebook: Notebook, session_factory
):
    repo = ChatRepository(session)
    chat_session = await repo.create_session(notebook.id)
    message = await ask(repo, chat_session, "First question")
    await session.commit()
    engine = RecordingEngine()

    await run(
        AnswerJob(
            engine=engine,
            session_factory=session_factory,
            session_id=chat_session.id,
            message_id=message.id,
            question="First question",
            notebook_id=notebook.id,
        )
    )

    assert engine.seen["history"] == []


async def test_a_question_whose_run_failed_is_left_out_of_the_history(
    session: AsyncSession, notebook: Notebook, session_factory
):
    """Its row stays — the user did ask it — but handed to the model it reads as two
    questions in a row, and the condenser would fold the dead one into the live one."""
    repo = ChatRepository(session)
    chat_session = await repo.create_session(notebook.id)
    await answered(repo, chat_session, "What is RRF?", "Reciprocal rank fusion.")
    # Both hang off the same answer: the failed run never moved the pointer, so the
    # next question was asked from the same place.
    await ask(repo, chat_session, "a question whose run failed")
    message = await ask(repo, chat_session, "and the second one?")
    await session.commit()
    engine = RecordingEngine()

    await run(
        AnswerJob(
            engine=engine,
            session_factory=session_factory,
            session_id=chat_session.id,
            message_id=message.id,
            question="and the second one?",
            notebook_id=notebook.id,
        )
    )

    assert [(t.role, t.content) for t in engine.seen["history"]] == [
        ("user", "What is RRF?"),
        ("assistant", "Reciprocal rank fusion."),
    ]


async def test_an_answer_stopped_before_its_first_token_is_left_out_with_its_question(
    session: AsyncSession, notebook: Notebook, session_factory
):
    repo = ChatRepository(session)
    chat_session = await repo.create_session(notebook.id)
    await answered(repo, chat_session, "Stopped at once", "", stopped=True)
    message = await ask(repo, chat_session, "Next question")
    await session.commit()
    engine = RecordingEngine()

    await run(
        AnswerJob(
            engine=engine,
            session_factory=session_factory,
            session_id=chat_session.id,
            message_id=message.id,
            question="Next question",
            notebook_id=notebook.id,
        )
    )

    assert engine.seen["history"] == []


# ── what the run writes down ─────────────────────────────────────────────────


async def test_the_retrieval_snapshot_is_persisted_and_counted_in_done(
    session: AsyncSession, notebook: Notebook, session_factory
):
    chat_session, message = await a_conversation(session, notebook, "why?")
    snapshot = [{"chunk_id": str(uuid.uuid4()), "score": 0.9} for _ in range(3)]

    events = await run(
        AnswerJob(
            engine=RecordingEngine(snapshot=snapshot),
            session_factory=session_factory,
            session_id=chat_session.id,
            message_id=message.id,
            question="why?",
            notebook_id=notebook.id,
        )
    )

    done = dict(events[-1][1])
    # What generation read, not how many chunks got cited: an answer that cited two
    # of ten sources still stood on ten.
    assert done["chunks_used_count"] == 3

    history = await ChatRepository(session).load_history(chat_session.id)
    assert history[-1].answer.retrieved_chunks_json == snapshot


async def test_each_cited_chunk_keeps_its_own_source(
    session: AsyncSession, notebook: Notebook, sources: list[Source], session_factory
):
    """A claim can rest on chunks from two documents, and the table records that."""
    chat_session, message = await a_conversation(session, notebook, "why?")
    chunk_ids = [uuid.uuid4(), uuid.uuid4()]
    citation = {
        "index": 1,
        "claim": "Both agree.",
        "source_chunk_ids": [str(chunk_id) for chunk_id in chunk_ids],
        "source_ids": [str(sources[0].id), str(sources[1].id)],
        "source_id": str(sources[0].id),
        "confidence": 0.9,
        "verified": True,
    }

    await run(
        AnswerJob(
            engine=RecordingEngine(citation=citation),
            session_factory=session_factory,
            session_id=chat_session.id,
            message_id=message.id,
            question="why?",
            notebook_id=notebook.id,
        )
    )

    history = await ChatRepository(session).load_history(chat_session.id)
    stored = history[-1].answer.citations[0]
    assert [chunk.source_id for chunk in stored.chunks] == [sources[0].id, sources[1].id]


def a_usage(operation: str, notebook_id: uuid.UUID, *, status: str = "ok") -> LLMUsage:
    return LLMUsage(
        operation=operation,
        notebook_id=notebook_id,
        provider="openai",
        model="gpt-4o-mini",
        input_tokens=100,
        output_tokens=20,
        cost_usd=Decimal("0.000027"),
        pricing_version="2026-08-01",
        latency_ms=250,
        status=status,
        error_type=None if status == "ok" else "RateLimitError",
    )


class BillingEngine(RecordingEngine):
    """Records two calls into the run's sink, as the real engine's LLMClients do."""

    def __init__(self, notebook_id: uuid.UUID, *, fail: bool = False) -> None:
        super().__init__()
        self._notebook_id = notebook_id
        self._fail = fail

    async def answer(self, question: str, **kwargs) -> AsyncIterator[tuple[str, dict]]:
        run = kwargs["run"]
        run.usage.record(a_usage("condense_query", self._notebook_id))
        yield "token", {"text": "An "}
        if self._fail:
            run.usage.record(a_usage("generate", self._notebook_id, status="error"))
            raise RuntimeError("provider down")
        run.usage.record(a_usage("generate", self._notebook_id))
        yield "token", {"text": "answer."}


class BillingTitler:
    async def title(self, question: str, *, notebook_id=None, usage=None) -> str:
        usage.record(a_usage("title", notebook_id))
        return "A title"


async def ledger(session: AsyncSession) -> list[LlmCall]:
    session.expire_all()
    return list((await session.execute(select(LlmCall).order_by(LlmCall.operation))).scalars())


async def test_every_call_of_an_answer_is_written_to_the_ledger_with_its_message(
    session: AsyncSession, notebook: Notebook, session_factory
):
    owner, notebook_id = notebook.user_id, notebook.id  # read before any expire_all()
    chat_session, message = await a_conversation(session, notebook, "and the second one?")
    chat_session_id = chat_session.id

    events = await run(
        AnswerJob(
            engine=BillingEngine(notebook.id),
            session_factory=session_factory,
            session_id=chat_session.id,
            message_id=message.id,
            question="and the second one?",
            notebook_id=notebook.id,
            titler=BillingTitler(),
            user_id=owner,
        )
    )

    answer_id = uuid.UUID(events[-1][1]["answer_id"])
    rows = await ledger(session)
    assert [row.operation for row in rows] == ["condense_query", "generate", "title"]
    assert {row.answer_id for row in rows} == {answer_id}
    assert {row.session_id for row in rows} == {chat_session_id}
    assert {row.user_id for row in rows} == {owner}
    assert {row.notebook_id for row in rows} == {notebook_id}
    assert rows[0].cost_usd == Decimal("0.000027")
    assert rows[0].status == LlmCallStatus.OK


async def test_a_failed_run_still_writes_the_calls_it_made(
    session: AsyncSession, notebook: Notebook, session_factory
):
    """They were billed. No answer exists to link them to, so answer_id is null —
    but they were spent in this chat, and per-chat usage must count them."""
    owner = notebook.user_id  # read before any expire_all()
    chat_session, message = await a_conversation(session, notebook, "and the second one?")
    chat_session_id = chat_session.id
    producer = AnswerJob(
        engine=BillingEngine(notebook.id, fail=True),
        session_factory=session_factory,
        session_id=chat_session.id,
        message_id=message.id,
        question="and the second one?",
        notebook_id=notebook.id,
        user_id=owner,
    )

    with pytest.raises(RuntimeError):
        await run(producer)

    rows = await ledger(session)
    assert [(row.operation, row.status) for row in rows] == [
        ("condense_query", LlmCallStatus.OK),
        ("generate", LlmCallStatus.ERROR),
    ]
    assert {row.answer_id for row in rows} == {None}
    assert {row.session_id for row in rows} == {chat_session_id}
    assert rows[1].error_type == "RateLimitError"


async def test_a_ledger_that_cannot_be_written_does_not_cost_the_answer(
    session: AsyncSession, notebook: Notebook, session_factory, monkeypatch
):
    async def broken(*_args, **_kwargs):
        raise RuntimeError("ledger table missing")

    monkeypatch.setattr(LlmCallRepository, "add_many", broken)
    chat_session, message = await a_conversation(session, notebook, "and the second one?")

    events = await run(
        AnswerJob(
            engine=BillingEngine(notebook.id),
            session_factory=session_factory,
            session_id=chat_session.id,
            message_id=message.id,
            question="and the second one?",
            notebook_id=notebook.id,
        )
    )

    assert events[-1][0] == "done"


async def test_ledger_rows_outlive_the_notebook_they_were_spent_on(
    session: AsyncSession, notebook: Notebook, session_factory
):
    """ON DELETE SET NULL: deleting a notebook must not shrink last month's bill."""
    owner, notebook_id = notebook.user_id, notebook.id  # read before any expire_all()
    chat_session, message = await a_conversation(session, notebook, "and the second one?")
    await run(
        AnswerJob(
            engine=BillingEngine(notebook.id),
            session_factory=session_factory,
            session_id=chat_session.id,
            message_id=message.id,
            question="and the second one?",
            notebook_id=notebook.id,
            user_id=owner,
        )
    )

    await session.delete(await session.get(Notebook, notebook_id))
    await session.commit()

    rows = await ledger(session)
    assert len(rows) == 2
    assert {(row.notebook_id, row.answer_id) for row in rows} == {(None, None)}
    assert {row.user_id for row in rows} == {owner}


# ── answered before verified ─────────────────────────────────────────────────


async def test_the_answer_is_saved_and_announced_before_its_citations_are_scored(
    session: AsyncSession, notebook: Notebook, sources: list[Source], session_factory
):
    chat_session, message = await a_conversation(session, notebook, "why?")
    producer = AnswerJob(
        engine=VerifyingEngine(sources),
        session_factory=session_factory,
        session_id=chat_session.id,
        message_id=message.id,
        question="why?",
        notebook_id=notebook.id,
    )

    names: list[str] = []
    saved_when_answered = None
    async for name, data in producer(StopSignal()):
        names.append(name)
        if name == "answered":
            async with session_factory() as probe:
                saved_when_answered = (
                    await probe.execute(select(ChatCitation.verified))
                ).scalars().all()
            answered_id = data["answer_id"]
        if name == "done":
            done = data

    # Saved (unscored) by the time the client may unlock; scored by `done`.
    assert names == ["token", "citation", "answered", "status", "citation", "done"]
    assert saved_when_answered == [False]
    assert answered_id == done["answer_id"]

    history = await ChatRepository(session).load_history(chat_session.id)
    stored = history[-1].answer.citations[0]
    await session.refresh(stored)
    assert stored.verified is True
    assert stored.confidence == pytest.approx(0.93)


async def test_a_failure_after_answered_still_ends_the_thread_with_done(
    session: AsyncSession, notebook: Notebook, sources: list[Source], session_factory
):
    """The client already acted on `answered`; an `error` now would contradict it."""
    chat_session, message = await a_conversation(session, notebook, "why?")
    events = await run(
        AnswerJob(
            engine=VerifyingEngine(sources, fail_after_verifying=True),
            session_factory=session_factory,
            session_id=chat_session.id,
            message_id=message.id,
            question="why?",
            notebook_id=notebook.id,
        )
    )

    assert [name for name, _ in events][-1] == "done"
    history = await ChatRepository(session).load_history(chat_session.id)
    assert history[-1].answer.content == "An answer [1]."
    assert history[-1].answer.citations[0].verified is False


# ── the latency budget ───────────────────────────────────────────────────────


class FailingEngine:
    async def answer(self, question: str, **_) -> AsyncIterator[tuple[str, dict]]:
        yield "token", {"text": "Half an"}
        raise RuntimeError("provider went away")


async def test_every_answer_logs_one_line_with_every_stage(
    session: AsyncSession, notebook: Notebook, sources: list[Source], session_factory
):
    chat_session, message = await a_conversation(session, notebook, "why?")
    with capture_logs() as logs:
        events = await run(
            AnswerJob(
                engine=VerifyingEngine(sources),
                session_factory=session_factory,
                session_id=chat_session.id,
                message_id=message.id,
                question="why?",
                notebook_id=notebook.id,
            )
        )

    [line] = [entry for entry in logs if entry["event"] == "chat.answer.timings"]
    assert line["outcome"] == "answered"
    assert line["session_id"] == str(chat_session.id)
    # The producer's own stages are measured; the engine's stay 0.0 because this
    # scripted engine records none — a stage that did not run, not a missing one.
    assert line["history_ms"] > 0
    assert line["persist_ms"] > 0
    assert line["retrieve_ms"] == 0.0
    assert line["ttft_ms"] is not None
    assert line["total_ms"] >= line["ttft_ms"]
    # `done` reports the same clock rather than a second reading of it.
    assert dict(events[-1][1])["generation_time_ms"] == int(line["total_ms"])


async def test_a_failed_answer_is_still_counted_in_the_budget(
    session: AsyncSession, notebook: Notebook, session_factory
):
    """A p95 over the answers that finished would hide the ones that did not."""
    chat_session, message = await a_conversation(session, notebook, "why?")
    with capture_logs() as logs, pytest.raises(RuntimeError):
        await run(
            AnswerJob(
                engine=FailingEngine(),
                session_factory=session_factory,
                session_id=chat_session.id,
                message_id=message.id,
                question="why?",
                notebook_id=notebook.id,
            )
        )

    [line] = [entry for entry in logs if entry["event"] == "chat.answer.timings"]
    assert line["outcome"] == "failed"
    assert line["ttft_ms"] is not None


# ── suggested follow-ups ─────────────────────────────────────────────────────


class PassageEngine(RecordingEngine):
    """Reports the passages it generated from, as the real engine does."""

    async def answer(self, question: str, **kwargs) -> AsyncIterator[tuple[str, dict]]:
        kwargs["run"].passages = ["RRF fuses rankings."]
        async for event in super().answer(question, **kwargs):
            yield event


class FakeSuggester:
    def __init__(self, questions: list[str] | None = None, *, error: bool = False) -> None:
        self._questions = questions or []
        self._error = error
        self.seen: dict = {}

    async def suggest_followups(self, question, answer, passages, *, notebook_id=None, usage=None):
        self.seen = {"question": question, "answer": answer, "passages": list(passages)}
        usage.record(a_usage("suggest_followups", notebook_id))
        if self._error:
            raise RuntimeError("provider down")
        return self._questions


async def test_followups_are_sent_before_done_and_saved_on_the_answer(
    session: AsyncSession, notebook: Notebook, session_factory
):
    chat_session, message = await a_conversation(session, notebook, "why?")
    suggester = FakeSuggester(["And then?", "Why not?"])
    events = await run(
        AnswerJob(
            engine=PassageEngine(),
            session_factory=session_factory,
            session_id=chat_session.id,
            message_id=message.id,
            question="why?",
            notebook_id=notebook.id,
            suggester=suggester,
        )
    )

    names = [name for name, _ in events]
    assert names[-2:] == ["suggestions", "done"]
    suggestions = dict(events)["suggestions"]
    assert suggestions["questions"] == ["And then?", "Why not?"]
    assert suggestions["answer_id"] == dict(events)["done"]["answer_id"]
    assert suggester.seen == {
        "question": "why?",
        "answer": "An answer.",
        "passages": ["RRF fuses rankings."],
    }

    session_id = chat_session.id
    session.expire_all()
    history = await ChatRepository(session).load_history(session_id)
    assert history[-1].answer.suggested_questions == ["And then?", "Why not?"]
    # On the answer's bill like every other call it made.
    assert "suggest_followups" in [row.operation for row in await ledger(session)]


async def test_a_failing_suggester_costs_the_chips_not_the_answer(
    session: AsyncSession, notebook: Notebook, session_factory
):
    chat_session, message = await a_conversation(session, notebook, "why?")
    events = await run(
        AnswerJob(
            engine=PassageEngine(),
            session_factory=session_factory,
            session_id=chat_session.id,
            message_id=message.id,
            question="why?",
            notebook_id=notebook.id,
            suggester=FakeSuggester(error=True),
        )
    )

    names = [name for name, _ in events]
    assert "suggestions" not in names
    assert names[-1] == "done"
    history = await ChatRepository(session).load_history(chat_session.id)
    assert history[-1].answer.suggested_questions is None


async def test_a_stopped_answer_gets_no_followups(
    session: AsyncSession, notebook: Notebook, session_factory
):
    chat_session, message = await a_conversation(session, notebook, "why?")
    suggester = FakeSuggester(["And then?"])
    stop = StopSignal()
    stop.request()
    producer = AnswerJob(
        engine=PassageEngine(),
        session_factory=session_factory,
        session_id=chat_session.id,
        message_id=message.id,
        question="why?",
        notebook_id=notebook.id,
        suggester=suggester,
    )
    events = [event async for event in producer(stop)]

    assert "suggestions" not in [name for name, _ in events]
    assert suggester.seen == {}


async def test_citation_scores_are_saved_before_the_chips_are_awaited(
    session: AsyncSession, notebook: Notebook, sources: list[Source], session_factory
):
    """The wait belongs to the chips: a reload while they are generated must already
    show the checkmarks."""
    chat_session, message = await a_conversation(session, notebook, "why?")
    producer = AnswerJob(
        engine=VerifyingEngine(sources),
        session_factory=session_factory,
        session_id=chat_session.id,
        message_id=message.id,
        question="why?",
        notebook_id=notebook.id,
        suggester=FakeSuggester(["And then?"]),
    )

    verified_when_suggested = None
    async for name, _ in producer(StopSignal()):
        if name == "suggestions":
            async with session_factory() as probe:
                verified_when_suggested = (
                    await probe.execute(select(ChatCitation.verified))
                ).scalars().all()

    assert verified_when_suggested == [True]


class ToolEngine(RecordingEngine):
    """Calls one tool the way the agent reports it: running twice, then done."""

    async def answer(self, question: str, **kwargs) -> AsyncIterator[tuple[str, dict]]:
        yield "tool", {"id": "c1", "name": "search_notebook", "state": "running"}
        done = {"id": "c1", "name": "search_notebook", "state": "done", "output": {"hits": 1}}
        yield "tool", done
        yield "tool", {
            "id": "c1",
            "name": "search_notebook",
            "state": "running",
            "input": {"query": "rrf"},
        }
        async for event in super().answer(question, **kwargs):
            yield event


async def test_the_answers_tool_calls_are_saved_merged_by_id(
    session: AsyncSession, notebook: Notebook, session_factory
):
    chat_session, message = await a_conversation(session, notebook, "why?")
    events = await run(
        AnswerJob(
            engine=ToolEngine(),
            session_factory=session_factory,
            session_id=chat_session.id,
            message_id=message.id,
            question="why?",
            notebook_id=notebook.id,
        )
    )

    assert [name for name, _ in events].count("tool") == 3
    history = await ChatRepository(session).load_history(chat_session.id)
    assert history[-1].answer.tool_calls == [
        {
            "id": "c1",
            "name": "search_notebook",
            "state": "done",
            "input": {"query": "rrf"},
            "output": {"hits": 1},
        }
    ]


class StoppedToolEngine(RecordingEngine):
    async def answer(self, question: str, **kwargs) -> AsyncIterator[tuple[str, dict]]:
        yield "tool", {"id": "c1", "name": "task", "state": "running"}
        async for event in super().answer(question, **kwargs):
            yield event


async def test_a_tool_still_running_when_the_answer_ends_is_saved_as_stopped(
    session: AsyncSession, notebook: Notebook, session_factory
):
    chat_session, message = await a_conversation(session, notebook, "why?")
    await run(
        AnswerJob(
            engine=StoppedToolEngine(),
            session_factory=session_factory,
            session_id=chat_session.id,
            message_id=message.id,
            question="why?",
            notebook_id=notebook.id,
        )
    )

    history = await ChatRepository(session).load_history(chat_session.id)
    assert history[-1].answer.tool_calls == [{"id": "c1", "name": "task", "state": "stopped"}]


async def test_an_answer_without_tools_saves_none(
    session: AsyncSession, notebook: Notebook, session_factory
):
    chat_session, message = await a_conversation(session, notebook, "why?")
    await run(
        AnswerJob(
            engine=RecordingEngine(),
            session_factory=session_factory,
            session_id=chat_session.id,
            message_id=message.id,
            question="why?",
            notebook_id=notebook.id,
        )
    )

    history = await ChatRepository(session).load_history(chat_session.id)
    assert history[-1].answer.tool_calls is None
