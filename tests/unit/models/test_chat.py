# /tests/unit/models/test_chat.py
"""The chat tables: scoping, cascades, and citations as rows.

The point of the relational shape is what these tests assert — a citation is a row
with a claim, and the chunks supporting it are rows of their own, so "which source is
cited most" is a GROUP BY rather than a scan of JSON blobs. A JSON column would pass
a "history reloads" test just as well; it would fail these.
"""

import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from models.chat import (
    ChatAnswer,
    ChatCitation,
    ChatCitationChunk,
    ChatMessage,
    ChatSession,
)
from models.notebook import Notebook
from models.source import Source, SourceStatus, SourceType
from models.user import User


async def a_notebook(session: AsyncSession) -> Notebook:
    user = User(email=f"{uuid.uuid4().hex}@example.com", firebase_uid=uuid.uuid4().hex)
    session.add(user)
    await session.flush()
    notebook = Notebook(user_id=user.id, name="Notebook")
    session.add(notebook)
    await session.flush()
    return notebook


async def a_source(session: AsyncSession, notebook: Notebook) -> Source:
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
    await session.flush()
    return source


async def an_answer(
    session: AsyncSession,
    notebook: Notebook,
    source: Source,
    *,
    claim: str = "The model scored 91.2 on the benchmark.",
    chunks: int = 2,
) -> ChatAnswer:
    chat_session = ChatSession(notebook_id=notebook.id, title="First question")
    session.add(chat_session)
    await session.flush()

    question = ChatMessage(
        session_id=chat_session.id, depth=1, content="What did it score?"
    )
    session.add(question)
    await session.flush()

    answer = ChatAnswer(
        message_id=question.id,
        variant_index=1,
        content="It scored 91.2 [1].",
        model_name="claude-sonnet-5",
    )
    session.add(answer)
    await session.flush()

    citation = ChatCitation(
        answer_id=answer.id, ordinal=1, claim=claim, confidence=0.9, verified=True
    )
    session.add(citation)
    await session.flush()

    for _ in range(chunks):
        session.add(
            ChatCitationChunk(
                citation_id=citation.id, chunk_id=uuid.uuid4(), source_id=source.id
            )
        )
    await session.flush()
    return answer


@pytest.mark.asyncio
async def test_a_session_belongs_to_a_notebook(session: AsyncSession) -> None:
    notebook = await a_notebook(session)

    chat_session = ChatSession(notebook_id=notebook.id)
    session.add(chat_session)
    await session.flush()

    assert chat_session.notebook_id == notebook.id
    # Nullable: the title is written from the first message, which has not arrived yet.
    assert chat_session.title is None


@pytest.mark.asyncio
async def test_deleting_a_notebook_takes_its_chat_with_it(session: AsyncSession) -> None:
    """The cascade has to reach five tables, or a deleted notebook leaves a transcript."""
    notebook = await a_notebook(session)
    source = await a_source(session, notebook)
    await an_answer(session, notebook, source)

    await session.delete(notebook)
    await session.flush()

    for model in (ChatSession, ChatMessage, ChatAnswer, ChatCitation, ChatCitationChunk):
        remaining = await session.scalar(select(func.count()).select_from(model))
        assert remaining == 0, model.__name__


@pytest.mark.asyncio
async def test_deleting_an_answer_takes_its_citations(session: AsyncSession) -> None:
    """Citations hang off the attempt that made them (D40), so a retry that is later
    deleted takes its own claims and leaves the other variant's untouched."""
    notebook = await a_notebook(session)
    source = await a_source(session, notebook)
    answer = await an_answer(session, notebook, source)

    await session.delete(answer)
    await session.flush()

    assert await session.scalar(select(func.count()).select_from(ChatCitation)) == 0
    assert await session.scalar(select(func.count()).select_from(ChatCitationChunk)) == 0


@pytest.mark.asyncio
async def test_a_deleted_source_leaves_its_citation_behind(session: AsyncSession) -> None:
    """SET NULL, not CASCADE: the answer was still given, and the transcript has to
    keep saying what was said even once the document is gone."""
    notebook = await a_notebook(session)
    source = await a_source(session, notebook)
    await an_answer(session, notebook, source)

    await session.delete(source)
    await session.flush()

    links = (await session.scalars(select(ChatCitationChunk))).all()
    assert len(links) == 2
    assert all(link.source_id is None for link in links)


@pytest.mark.asyncio
async def test_which_source_is_cited_most_is_one_group_by(session: AsyncSession) -> None:
    """The whole reason citations are rows — this query is impossible over a blob."""
    notebook = await a_notebook(session)
    popular, quiet = await a_source(session, notebook), await a_source(session, notebook)
    await an_answer(session, notebook, popular, chunks=3)
    await an_answer(session, notebook, quiet, chunks=1)

    ranked = (
        await session.execute(
            select(ChatCitationChunk.source_id, func.count().label("times"))
            .group_by(ChatCitationChunk.source_id)
            .order_by(func.count().desc())
        )
    ).all()

    assert ranked[0] == (popular.id, 3)
    assert ranked[1] == (quiet.id, 1)


@pytest.mark.asyncio
async def test_two_answers_cannot_share_a_variant_number(session: AsyncSession) -> None:
    """"2 / 3" has to mean the same thing on every reload, so the database refuses
    two attempts numbered alike rather than leaving the client to sort it out."""
    notebook = await a_notebook(session)
    source = await a_source(session, notebook)
    first = await an_answer(session, notebook, source)

    session.add(ChatAnswer(message_id=first.message_id, variant_index=1, content="again"))
    with pytest.raises(IntegrityError):
        await session.flush()


@pytest.mark.asyncio
async def test_deleting_an_answer_takes_the_branch_that_grew_from_it(
    session: AsyncSession,
) -> None:
    """`parent_answer_id` cascades: an attempt and everything asked after it are one
    branch, and half a branch is a transcript that starts mid-sentence."""
    notebook = await a_notebook(session)
    source = await a_source(session, notebook)
    answer = await an_answer(session, notebook, source)

    question = await session.get(ChatMessage, answer.message_id)
    follow_up = ChatMessage(
        session_id=question.session_id,
        parent_answer_id=answer.id,
        content="and then?",
        depth=2,
    )
    session.add(follow_up)
    await session.flush()
    session.add(ChatAnswer(message_id=follow_up.id, variant_index=1, content="then this"))
    await session.flush()

    await session.delete(answer)
    await session.flush()

    remaining = (await session.scalars(select(ChatMessage))).all()
    assert [message.content for message in remaining] == ["What did it score?"]
    assert await session.scalar(select(func.count()).select_from(ChatAnswer)) == 0


@pytest.mark.asyncio
async def test_a_deleted_answer_leaves_the_session_pointing_at_nothing(
    session: AsyncSession,
) -> None:
    """SET NULL, not CASCADE: losing an attempt must not delete the conversation."""
    notebook = await a_notebook(session)
    source = await a_source(session, notebook)
    answer = await an_answer(session, notebook, source)
    question = await session.get(ChatMessage, answer.message_id)
    chat_session = await session.get(ChatSession, question.session_id)
    chat_session.active_answer_id = answer.id
    await session.flush()

    await session.delete(answer)
    await session.flush()
    await session.refresh(chat_session)

    assert chat_session.active_answer_id is None
