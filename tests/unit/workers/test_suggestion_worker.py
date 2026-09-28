# /tests/unit/workers/test_suggestion_worker.py
"""refresh_starter_questions: regenerate when the sources changed, and only then.

The chat model is LangChain's scripted fake behind a real `LLMClient`, so the ledger
row is the one production writes; Qdrant is a fake that records what was sampled.
"""

import uuid

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import AuthSettings, Settings
from models.llm_call import LlmCall
from models.notebook import Notebook
from models.source import Source, SourceStatus, SourceType
from models.user import User
from rag.schemas import Chunk
from services.suggestions import starter_fingerprint
from workers.suggestion_worker import refresh_starter_questions


class FakeDatabase:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def session(self) -> "FakeDatabase":
        return self

    async def __aenter__(self) -> AsyncSession:
        return self._session

    async def __aexit__(self, *exc_info: object) -> None:
        return None


class FakeVectorStore:
    def __init__(self) -> None:
        self.sampled: list[tuple[list[uuid.UUID], int]] = []

    async def sample_chunks(self, notebook_id, source_ids, *, per_source):
        self.sampled.append((list(source_ids), per_source))
        return [
            Chunk(
                source_id=source_id,
                source_type="text",
                chunk_index=0,
                text=f"Opening of {source_id}.",
                section_path=[],
            )
            for source_id in source_ids
        ]


@pytest.fixture
async def notebook(session: AsyncSession) -> Notebook:
    user = User(email=f"{uuid.uuid4().hex}@example.com", firebase_uid=uuid.uuid4().hex)
    session.add(user)
    await session.flush()
    notebook = Notebook(user_id=user.id, name="Notebook")
    session.add(notebook)
    await session.commit()
    return notebook


async def add_source(session: AsyncSession, notebook: Notebook, status: SourceStatus) -> Source:
    source = Source(
        notebook_id=notebook.id,
        filename=f"{uuid.uuid4().hex}.txt",
        source_type=SourceType.TEXT,
        status=status,
        content_hash=uuid.uuid4().hex * 2,
        file_size_bytes=5,
        storage_key=f"{notebook.id}/{uuid.uuid4()}/note.txt",
    )
    session.add(source)
    await session.commit()
    return source


# Built here rather than taken from the `settings` fixture, which every test would
# then have to thread through; `_env_file=None` for the fixture's reason.
SETTINGS = Settings(_env_file=None, environment="test", auth=AuthSettings(provider="dev"))


def context(session, vector_store, reply: str = '{"questions": ["What is it?", "Why?"]}'):
    return {
        "database": FakeDatabase(session),
        "vector_store": vector_store,
        "settings": SETTINGS,
        "chat_model": FakeListChatModel(responses=[reply]),
    }


async def test_starters_are_generated_from_the_processed_sources(
    session: AsyncSession, notebook: Notebook
):
    processed = await add_source(session, notebook, SourceStatus.PROCESSED)
    await add_source(session, notebook, SourceStatus.PENDING)
    vector_store = FakeVectorStore()

    await refresh_starter_questions(context(session, vector_store), str(notebook.id))

    await session.refresh(notebook)
    assert notebook.starter_questions == ["What is it?", "Why?"]
    assert notebook.starter_fingerprint == starter_fingerprint([processed.id])
    # Only what can be answered from: the pending source is not sampled.
    per_source = SETTINGS.suggestions.starter_chunks_per_source
    assert vector_store.sampled == [([processed.id], per_source)]
    calls = (await session.execute(select(LlmCall.operation, LlmCall.user_id))).all()
    assert calls == [("suggest_starters", notebook.user_id)]


async def test_an_up_to_date_notebook_is_left_alone(session: AsyncSession, notebook: Notebook):
    source = await add_source(session, notebook, SourceStatus.PROCESSED)
    notebook.starter_questions = ["Old?"]
    notebook.starter_fingerprint = starter_fingerprint([source.id])
    await session.commit()
    vector_store = FakeVectorStore()

    await refresh_starter_questions(context(session, vector_store), str(notebook.id))

    await session.refresh(notebook)
    assert notebook.starter_questions == ["Old?"]
    assert vector_store.sampled == []


async def test_an_unreadable_reply_keeps_the_notebook_stale(
    session: AsyncSession, notebook: Notebook
):
    await add_source(session, notebook, SourceStatus.PROCESSED)

    await refresh_starter_questions(
        context(session, FakeVectorStore(), reply="   "), str(notebook.id)
    )

    await session.refresh(notebook)
    assert notebook.starter_questions is None
    assert notebook.starter_fingerprint is None


async def test_a_notebook_with_no_sources_gets_an_empty_set(
    session: AsyncSession, notebook: Notebook
):
    vector_store = FakeVectorStore()

    await refresh_starter_questions(context(session, vector_store), str(notebook.id))

    await session.refresh(notebook)
    assert notebook.starter_questions == []
    assert notebook.starter_fingerprint == starter_fingerprint([])
    assert vector_store.sampled == []


async def test_no_chat_model_is_a_no_op(session: AsyncSession, notebook: Notebook):
    await add_source(session, notebook, SourceStatus.PROCESSED)
    ctx = context(session, FakeVectorStore()) | {"chat_model": None}

    await refresh_starter_questions(ctx, str(notebook.id))

    await session.refresh(notebook)
    assert notebook.starter_fingerprint is None
