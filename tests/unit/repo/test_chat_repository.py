# /tests/unit/repo/test_chat_repository.py
"""ChatRepository: writing a turn, reading history back, counting citations.

"History reloads with citations intact" is the acceptance criterion, and the honest
test of it is a *second* session object reading what the first one wrote — an
assertion against the objects still in the identity map would pass even if nothing
had been persisted at all.
"""

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from models.notebook import Notebook
from models.source import Source, SourceStatus, SourceType
from models.user import User
from repo.chat import ChatRepository, CitationDraft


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
async def source(session: AsyncSession, notebook: Notebook) -> Source:
    source = Source(
        notebook_id=notebook.id,
        filename="paper.pdf",
        source_type=SourceType.PDF,
        status=SourceStatus.PROCESSED,
        content_hash=uuid.uuid4().hex * 2,
        file_size_bytes=10,
        storage_key=f"{notebook.id}/{uuid.uuid4()}/paper.pdf",
    )
    session.add(source)
    await session.commit()
    return source


@pytest.fixture
def repo(session: AsyncSession) -> ChatRepository:
    return ChatRepository(session)


def a_citation(source: Source, *, ordinal: int = 1, chunks: int = 2) -> CitationDraft:
    return CitationDraft(
        ordinal=ordinal,
        claim="The model scored 91.2.",
        confidence=0.87,
        verified=True,
        chunks=[(uuid.uuid4(), source.id) for _ in range(chunks)],
    )


async def a_turn(
    repo: ChatRepository,
    chat,
    question: str,
    answer: str,
    *,
    citations=(),
    model_name: str = "claude-sonnet-5",
):
    """One full exchange on the active branch — the shape almost every test needs."""
    message = await repo.append_question(
        chat, question, parent_answer_id=chat.active_answer_id
    )
    return await repo.append_answer(
        chat, message, answer, model_name=model_name, citations=list(citations)
    )


@pytest.mark.asyncio
async def test_a_turn_survives_a_brand_new_session(
    engine: AsyncEngine, session: AsyncSession, repo: ChatRepository,
    notebook: Notebook, source: Source,
) -> None:
    """The reload test: written by one session, read by another that shares nothing."""
    chat = await repo.create_session(notebook.id, title="Benchmarks")
    await a_turn(repo, chat, "What did it score?", "It scored 91.2 [1].",
                 citations=[a_citation(source)])
    await session.commit()

    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as fresh:
        history = await ChatRepository(fresh).load_history(chat.id)

    assert [turn.question.content for turn in history] == ["What did it score?"]
    answer = history[0].answer
    assert answer.model_name == "claude-sonnet-5"
    assert [citation.claim for citation in answer.citations] == ["The model scored 91.2."]
    assert len(answer.citations[0].chunks) == 2
    assert answer.citations[0].chunks[0].source_id == source.id


@pytest.mark.asyncio
async def test_history_is_oldest_first_and_citations_keep_their_numbering(
    repo: ChatRepository, notebook: Notebook, source: Source, session: AsyncSession
) -> None:
    """[2] must still be [2] after a reload, whatever order the rows come back in."""
    chat = await repo.create_session(notebook.id)
    await a_turn(repo, chat, "first", "second", model_name="m",
                 citations=[a_citation(source, ordinal=2), a_citation(source, ordinal=1)])
    await session.commit()

    history = await repo.load_history(chat.id)

    assert [turn.question.content for turn in history] == ["first"]
    assert history[0].answer.content == "second"
    assert [citation.ordinal for citation in history[0].answer.citations] == [1, 2]


@pytest.mark.asyncio
async def test_a_question_awaiting_its_answer_is_still_in_the_history(
    repo: ChatRepository, notebook: Notebook, session: AsyncSession
) -> None:
    """The route commits the question before the run starts, so a client reloading
    mid-answer has to see what it just asked — with nothing answering it yet."""
    chat = await repo.create_session(notebook.id)
    await repo.append_question(chat, "a question", parent_answer_id=None)
    await session.commit()

    history = await repo.load_history(chat.id)

    assert [turn.question.content for turn in history] == ["a question"]
    assert history[0].answer is None
    assert history[0].variants == ()


@pytest.mark.asyncio
async def test_sessions_are_listed_newest_first_within_their_notebook(
    repo: ChatRepository, notebook: Notebook, session: AsyncSession
) -> None:
    other_notebook = Notebook(user_id=notebook.user_id, name="Elsewhere")
    session.add(other_notebook)
    await session.flush()
    mine = [await repo.create_session(notebook.id, title=f"s{index}") for index in range(2)]
    await repo.create_session(other_notebook.id, title="not mine")
    await session.commit()

    scope = repo.in_notebook(notebook.id)
    listed = await repo.list_page(scope, limit=10, offset=0)

    assert {chat.id for chat in listed} == {chat.id for chat in mine}
    assert await repo.count(scope) == 2


@pytest.mark.asyncio
async def test_a_new_turn_moves_its_session_to_the_top_of_the_list(
    engine: AsyncEngine, repo: ChatRepository, notebook: Notebook, session: AsyncSession
) -> None:
    """`updated_at` is "last active": a message bumps it even though the insert is
    into `chat_messages`, not into the session's own row."""
    older = await repo.create_session(notebook.id, title="older")
    newer = await repo.create_session(notebook.id, title="newer")
    # Pinned in the past rather than slept apart: SQLite's CURRENT_TIMESTAMP has
    # one-second resolution, so two sessions created in one test tie.
    older.updated_at = datetime(2020, 1, 1, tzinfo=UTC)
    newer.updated_at = datetime(2021, 1, 1, tzinfo=UTC)
    await session.commit()

    await repo.append_question(older, "back to this one", parent_answer_id=None)
    await session.commit()

    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as fresh:
        fresh_repo = ChatRepository(fresh)
        listed = await fresh_repo.list_page(fresh_repo.in_notebook(notebook.id), limit=10, offset=0)

    assert [chat.title for chat in listed] == ["older", "newer"]
    assert listed[0].updated_at.year > 2021


@pytest.mark.asyncio
async def test_most_cited_sources_ranks_them(
    repo: ChatRepository, notebook: Notebook, session: AsyncSession, source: Source
) -> None:
    """The feature a JSON column cannot serve: cited-ness as a query."""
    quiet = Source(
        notebook_id=notebook.id,
        filename="quiet.pdf",
        source_type=SourceType.PDF,
        status=SourceStatus.PROCESSED,
        content_hash=uuid.uuid4().hex * 2,
        file_size_bytes=10,
        storage_key=f"{notebook.id}/{uuid.uuid4()}/quiet.pdf",
    )
    session.add(quiet)
    await session.flush()

    chat = await repo.create_session(notebook.id)
    await a_turn(
        repo,
        chat,
        "which sources?",
        "answer",
        model_name="m",
        citations=[
            a_citation(source, ordinal=1, chunks=3),
            CitationDraft(
                ordinal=2,
                claim="quiet claim",
                confidence=0.5,
                verified=False,
                chunks=[(uuid.uuid4(), quiet.id)],
            ),
        ],
    )
    await session.commit()

    ranked = await repo.most_cited_sources(notebook.id)

    assert ranked == [(source.id, 3), (quiet.id, 1)]
    # Paged like every other list: the second page starts where the first stopped,
    # and the count is of distinct sources, not of citation rows.
    assert await repo.most_cited_sources(notebook.id, limit=1, offset=1) == [(quiet.id, 1)]
    assert await repo.count_cited_sources(notebook.id) == 2


@pytest.mark.asyncio
async def test_citation_counting_ignores_other_notebooks(
    repo: ChatRepository, notebook: Notebook, session: AsyncSession, source: Source
) -> None:
    """Scoped by notebook, or one busy notebook decides every other one's ranking."""
    elsewhere = Notebook(user_id=notebook.user_id, name="Elsewhere")
    session.add(elsewhere)
    await session.flush()
    their_chat = await repo.create_session(elsewhere.id)
    await a_turn(repo, their_chat, "q", "answer", model_name="m",
                 citations=[a_citation(source, chunks=5)])
    await session.commit()

    assert await repo.most_cited_sources(notebook.id) == []
    assert await repo.count_cited_sources(notebook.id) == 0


@pytest.mark.asyncio
async def test_an_edit_awaiting_its_answer_shows_in_place_of_the_question_it_edits(
    repo: ChatRepository, notebook: Notebook, session: AsyncSession
) -> None:
    """D41: the pointer moves to the edited question's parent at once, so the edit is
    the unanswered tail — through a reload mid-answer, and after a run that failed."""
    chat = await repo.create_session(notebook.id)
    await a_turn(repo, chat, "Q1", "A1")
    await a_turn(repo, chat, "Q2", "A2")
    history = await repo.load_history(chat.id)
    original = history[1].question

    edited = await repo.edit_question(chat, original, "Q2 edited")
    await session.commit()

    history = await repo.load_history(chat.id)
    assert [turn.question.content for turn in history] == ["Q1", "Q2 edited"]
    assert history[1].answer is None
    assert {q.id for q in history[1].question_variants} == {original.id, edited.id}


@pytest.mark.asyncio
async def test_an_unanswered_edit_is_not_offered_once_switched_away_from(
    repo: ChatRepository, notebook: Notebook, session: AsyncSession
) -> None:
    """Its run failed and the user went back to the original: the pointer cannot name
    a question without an answer, so the switcher must not offer one."""
    chat = await repo.create_session(notebook.id)
    await a_turn(repo, chat, "Q1", "A1")
    original = (await repo.load_history(chat.id))[0].question
    await repo.edit_question(chat, original, "Q1 edited")

    await repo.set_active_question(chat, original)
    await session.commit()

    history = await repo.load_history(chat.id)
    assert [turn.question.content for turn in history] == ["Q1"]
    assert [q.id for q in history[0].question_variants] == [original.id]
