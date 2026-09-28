# /tests/unit/api/test_source_cascade.py
"""Deleting one source takes its points and its blob with it.

Same asymmetry as the notebook cascade, one level down: the row is the only thing
that names the source's points and its object prefix, so the external stores go
first and the row is committed last. The difference is the reach — a source delete
must not touch its notebook's collection, only the source's points inside it.
"""

import uuid
from collections.abc import AsyncIterator

import pytest
from conftest import auth_header
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from api.app import create_app
from api.dependencies import get_queue, get_session, get_storage, get_vector_store
from config import Settings
from models.source import Source, SourceStatus, SourceType

OWNER = "source-owner@example.com"


class FakeVectorStore:
    def __init__(self, *, fails: bool = False) -> None:
        self.deleted: list[tuple[str, uuid.UUID]] = []
        self.dropped: list[str] = []
        self.fails = fails

    async def delete_source(self, notebook_id: object, source_id: uuid.UUID) -> None:
        if self.fails:
            raise RuntimeError("qdrant is down")
        self.deleted.append((str(notebook_id), source_id))

    async def delete_notebook(self, notebook_id: object) -> None:
        self.dropped.append(str(notebook_id))


class FakeStorage:
    def __init__(self) -> None:
        self.prefixes: list[str] = []

    async def delete_prefix(self, prefix: str) -> int:
        self.prefixes.append(prefix)
        return 1


class FakeQueue:
    def __init__(self) -> None:
        self.jobs: list[tuple[str, dict]] = []

    async def enqueue_job(self, func_name: str, **kwargs: object) -> None:
        self.jobs.append((func_name, kwargs))


def client_with(
    settings: Settings,
    session: AsyncSession,
    vector_store: object,
    storage: object,
    queue: object | None = None,
) -> AsyncClient:
    app = create_app(settings)

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = _session_override
    app.dependency_overrides[get_vector_store] = lambda: vector_store
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_queue] = lambda: queue or FakeQueue()
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def a_notebook_with_a_source(
    client: AsyncClient, session: AsyncSession
) -> tuple[str, Source]:
    """A notebook through the API, then a source row written straight to the session.

    Going through POST /sources would upload a file into whatever storage fake this
    test installed; the row is all this test needs, and writing it here keeps the
    delete the only thing under test.
    """
    response = await client.post(
        "/notebooks", json={"name": "Sourced"}, headers=auth_header(OWNER)
    )
    assert response.status_code == 201
    notebook_id = response.json()["id"]

    source = Source(
        notebook_id=uuid.UUID(notebook_id),
        filename="note.txt",
        source_type=SourceType.TEXT,
        status=SourceStatus.PROCESSED,
        content_hash="0" * 64,
        file_size_bytes=5,
        storage_key=f"{notebook_id}/{uuid.uuid4()}/note.txt",
    )
    session.add(source)
    await session.commit()
    return notebook_id, source


@pytest.mark.asyncio
async def test_delete_removes_the_sources_points_and_blob(
    settings: Settings, session: AsyncSession
) -> None:
    vector_store = FakeVectorStore()
    storage = FakeStorage()

    async with client_with(settings, session, vector_store, storage) as client:
        notebook_id, source = await a_notebook_with_a_source(client, session)
        source_id = source.id

        response = await client.delete(f"/sources/{source_id}", headers=auth_header(OWNER))

    assert response.status_code == 204
    assert vector_store.deleted == [(notebook_id, source_id)]
    # The source's own prefix, not the notebook's: deleting one source must leave the
    # notebook's other sources' files exactly where they are.
    assert storage.prefixes == [f"{notebook_id}/{source_id}/"]
    # And the collection survives — it belongs to the notebook, not to this source.
    assert vector_store.dropped == []


@pytest.mark.asyncio
async def test_delete_asks_for_the_starter_questions_to_be_regenerated(
    settings: Settings, session: AsyncSession
) -> None:
    queue = FakeQueue()

    async with client_with(settings, session, FakeVectorStore(), FakeStorage(), queue) as client:
        notebook_id, source = await a_notebook_with_a_source(client, session)
        response = await client.delete(f"/sources/{source.id}", headers=auth_header(OWNER))

    assert response.status_code == 204
    [(name, kwargs)] = queue.jobs
    assert name == "refresh_starter_questions"
    assert kwargs["notebook_id"] == notebook_id


@pytest.mark.asyncio
async def test_the_row_survives_when_qdrant_refuses(
    settings: Settings, session: AsyncSession
) -> None:
    vector_store = FakeVectorStore(fails=True)
    storage = FakeStorage()

    async with client_with(settings, session, vector_store, storage) as client:
        _, source = await a_notebook_with_a_source(client, session)
        source_id = source.id

        with pytest.raises(RuntimeError):
            await client.delete(f"/sources/{source_id}", headers=auth_header(OWNER))

    session.expunge_all()
    assert await session.get(Source, source_id) is not None
