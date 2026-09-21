# /tests/unit/services/test_answer_producer.py
"""What `build_producer` does around an engine: read the conversation, write the answer.

The engine is a scripted fake — what is under test is the run's own bookkeeping, not
what a model says. The database is the real in-memory one, because the two things
worth proving here are both about rows: that the engine is handed the conversation
as it actually stands, and that everything the answer produced survives the run.
"""

import contextlib
import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from models.chat import ChatRole
from models.notebook import Notebook
from models.source import Source, SourceStatus, SourceType
from models.user import User
from repo.chat import ChatRepository
from services.chat_answers import build_producer
from services.chat_runner import StopSignal

NOTEBOOK_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")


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


async def a_conversation(session: AsyncSession, notebook: Notebook, question: str):
    """A session with one answered turn behind it, then `question` asked."""
    repo = ChatRepository(session)
    chat_session = await repo.create_session(notebook.id)
    await repo.append_user_message(chat_session, "What is RRF?")
    await repo.append_assistant_message(chat_session, "Reciprocal rank fusion.")
    await repo.append_user_message(chat_session, question)
    await session.commit()
    return chat_session


# ── what the engine is handed ────────────────────────────────────────────────


async def test_the_engine_receives_the_notebook_and_the_conversation(
    session: AsyncSession, notebook: Notebook, session_factory
):
    chat_session = await a_conversation(session, notebook, "and the second one?")
    engine = RecordingEngine()

    await run(
        build_producer(
            engine=engine,
            session_factory=session_factory,
            session_id=chat_session.id,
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
    chat_session = await a_conversation(session, notebook, "and the second one?")
    engine = RecordingEngine()

    await run(
        build_producer(
            engine=engine,
            session_factory=session_factory,
            session_id=chat_session.id,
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
    await repo.append_user_message(chat_session, "First question")
    await session.commit()
    engine = RecordingEngine()

    await run(
        build_producer(
            engine=engine,
            session_factory=session_factory,
            session_id=chat_session.id,
            question="First question",
            notebook_id=notebook.id,
        )
    )

    assert engine.seen["history"] == []


# ── what the run writes down ─────────────────────────────────────────────────


async def test_the_retrieval_snapshot_is_persisted_and_counted_in_done(
    session: AsyncSession, notebook: Notebook, session_factory
):
    chat_session = await a_conversation(session, notebook, "why?")
    snapshot = [{"chunk_id": str(uuid.uuid4()), "score": 0.9} for _ in range(3)]

    events = await run(
        build_producer(
            engine=RecordingEngine(snapshot=snapshot),
            session_factory=session_factory,
            session_id=chat_session.id,
            question="why?",
            notebook_id=notebook.id,
        )
    )

    done = dict(events[-1][1])
    # What generation read, not how many chunks got cited: an answer that cited two
    # of ten sources still stood on ten.
    assert done["chunks_used_count"] == 3

    messages = await ChatRepository(session).load_history(chat_session.id)
    assert messages[-1].retrieved_chunks_json == snapshot


async def test_each_cited_chunk_keeps_its_own_source(
    session: AsyncSession, notebook: Notebook, sources: list[Source], session_factory
):
    """A claim can rest on chunks from two documents, and the table records that."""
    chat_session = await a_conversation(session, notebook, "why?")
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
        build_producer(
            engine=RecordingEngine(citation=citation),
            session_factory=session_factory,
            session_id=chat_session.id,
            question="why?",
            notebook_id=notebook.id,
        )
    )

    messages = await ChatRepository(session).load_history(chat_session.id)
    stored = messages[-1].citations[0]
    assert [chunk.source_id for chunk in stored.chunks] == [sources[0].id, sources[1].id]


async def test_an_engine_that_sends_only_the_singular_source_id_still_persists(
    session: AsyncSession, notebook: Notebook, sources: list[Source], session_factory
):
    """The documented §7.2 payload has one `source_id`; `source_ids` is additive."""
    chat_session = await a_conversation(session, notebook, "why?")
    citation = {
        "index": 1,
        "claim": "It says so.",
        "source_chunk_ids": [str(uuid.uuid4()), str(uuid.uuid4())],
        "source_id": str(sources[0].id),
        "confidence": 0.8,
        "verified": False,
    }

    await run(
        build_producer(
            engine=RecordingEngine(citation=citation),
            session_factory=session_factory,
            session_id=chat_session.id,
            question="why?",
            notebook_id=notebook.id,
        )
    )

    messages = await ChatRepository(session).load_history(chat_session.id)
    stored = messages[-1].citations[0]
    assert [chunk.source_id for chunk in stored.chunks] == [sources[0].id, sources[0].id]
    assert messages[-1].role is ChatRole.ASSISTANT
