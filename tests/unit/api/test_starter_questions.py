# /tests/unit/api/test_starter_questions.py
"""GET /notebooks/{id}/starter-questions serves what the worker wrote, and asks for a
refresh — never generates — when that no longer matches the notebook's sources."""

import uuid
from collections.abc import AsyncIterator

import pytest
from conftest import auth_header
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from api.app import create_app
from api.dependencies import get_queue, get_session
from config import Settings
from models.notebook import Notebook
from models.source import Source, SourceStatus, SourceType
from services.suggestions import starter_fingerprint, starter_job_id

OWNER = "starter-owner@example.com"


class FakeQueue:
    def __init__(self) -> None:
        self.jobs: list[tuple[str, dict]] = []

    async def enqueue_job(self, func_name: str, **kwargs: object) -> None:
        self.jobs.append((func_name, kwargs))


@pytest.fixture
def queue() -> FakeQueue:
    return FakeQueue()


@pytest.fixture
async def client(
    settings: Settings, session: AsyncSession, queue: FakeQueue
) -> AsyncIterator[AsyncClient]:
    app = create_app(settings)

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = _session_override
    app.dependency_overrides[get_queue] = lambda: queue
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def a_notebook(client: AsyncClient, session: AsyncSession) -> Notebook:
    response = await client.post("/notebooks", json={"name": "N"}, headers=auth_header(OWNER))
    return await session.get(Notebook, uuid.UUID(response.json()["id"]))


async def a_source(session: AsyncSession, notebook: Notebook) -> Source:
    source = Source(
        notebook_id=notebook.id,
        filename="note.txt",
        source_type=SourceType.TEXT,
        status=SourceStatus.PROCESSED,
        content_hash=uuid.uuid4().hex * 2,
        file_size_bytes=5,
        storage_key=f"{notebook.id}/{uuid.uuid4()}/note.txt",
    )
    session.add(source)
    await session.commit()
    return source


async def starters(client: AsyncClient, notebook: Notebook):
    return await client.get(
        f"/notebooks/{notebook.id}/starter-questions", headers=auth_header(OWNER)
    )


async def test_current_questions_are_ready(client, session, queue) -> None:
    notebook = await a_notebook(client, session)
    source = await a_source(session, notebook)
    notebook.starter_questions = ["What is it?"]
    notebook.starter_fingerprint = starter_fingerprint([source.id])
    await session.commit()

    response = await starters(client, notebook)

    assert response.status_code == 200
    assert response.json() == {"questions": ["What is it?"], "status": "ready"}
    assert queue.jobs == []


async def test_stale_questions_are_served_and_a_refresh_is_queued(client, session, queue) -> None:
    notebook = await a_notebook(client, session)
    notebook.starter_questions = ["About a deleted source?"]
    notebook.starter_fingerprint = "0" * 64
    await session.commit()
    source = await a_source(session, notebook)

    response = await starters(client, notebook)

    assert response.json() == {"questions": ["About a deleted source?"], "status": "pending"}
    [(name, kwargs)] = queue.jobs
    assert name == "refresh_starter_questions"
    assert kwargs["_job_id"] == starter_job_id(notebook.id, starter_fingerprint([source.id]))


async def test_a_notebook_with_no_sources_has_nothing_to_ask(client, session, queue) -> None:
    notebook = await a_notebook(client, session)

    response = await starters(client, notebook)

    assert response.json() == {"questions": [], "status": "ready"}
    assert queue.jobs == []


async def test_another_users_notebook_is_not_found(client, session) -> None:
    notebook = await a_notebook(client, session)

    response = await client.get(
        f"/notebooks/{notebook.id}/starter-questions",
        headers=auth_header("someone-else@example.com"),
    )

    assert response.status_code == 404
