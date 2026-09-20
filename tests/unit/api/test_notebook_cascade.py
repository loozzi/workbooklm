# /tests/unit/api/test_notebook_cascade.py
"""Deleting a notebook reaches all three stores, in the order that cannot orphan.

Postgres cascades to sources by itself (FK ON DELETE CASCADE); Qdrant and MinIO do
not, so the handler has to ask. The order is the part under test: the external stores
go first and the row is committed last, because a row outliving its blobs is a
retryable delete while blobs outliving their row are unreachable forever — nothing
left in Postgres names them.

Fakes rather than the real clients: what is pinned here is which calls the handler
makes and when, and that is decided before any bytes leave the process. The proof
that a real Qdrant then holds zero points lives in tests/integration/.
"""

import uuid
from collections.abc import AsyncIterator

import pytest
from conftest import auth_header
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from api.app import create_app
from api.dependencies import get_session, get_storage, get_vector_store
from config import Settings
from models.notebook import Notebook

OWNER = "owner@example.com"


class FakeVectorStore:
    """Records the notebooks it was asked to drop; optionally refuses to."""

    def __init__(self, *, fails: bool = False) -> None:
        self.dropped: list[str] = []
        self.fails = fails

    async def delete_notebook(self, notebook_id: object) -> None:
        if self.fails:
            raise RuntimeError("qdrant is down")
        self.dropped.append(str(notebook_id))


class FakeStorage:
    """Records the prefixes it was asked to empty."""

    def __init__(self) -> None:
        self.prefixes: list[str] = []

    async def delete_prefix(self, prefix: str) -> int:
        self.prefixes.append(prefix)
        return 0


@pytest.fixture
async def cascade_client(
    settings: Settings, session: AsyncSession
) -> AsyncIterator[tuple[AsyncClient, FakeVectorStore, FakeStorage]]:
    vector_store = FakeVectorStore()
    storage = FakeStorage()

    async with _client_with(settings, session, vector_store, storage) as client:
        yield client, vector_store, storage


def _client_with(
    settings: Settings,
    session: AsyncSession,
    vector_store: object,
    storage: object,
) -> AsyncClient:
    app = create_app(settings)

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = _session_override
    app.dependency_overrides[get_vector_store] = lambda: vector_store
    app.dependency_overrides[get_storage] = lambda: storage
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def create_notebook(client: AsyncClient) -> str:
    response = await client.post(
        "/notebooks", json={"name": "Cascade"}, headers=auth_header(OWNER)
    )
    assert response.status_code == 201
    return response.json()["id"]


@pytest.mark.asyncio
async def test_delete_drops_the_notebooks_collection_and_blobs(
    cascade_client: tuple[AsyncClient, FakeVectorStore, FakeStorage],
) -> None:
    client, vector_store, storage = cascade_client
    notebook_id = await create_notebook(client)

    response = await client.delete(f"/notebooks/{notebook_id}", headers=auth_header(OWNER))

    assert response.status_code == 204
    assert vector_store.dropped == [notebook_id]
    # The trailing slash is what keeps the delete inside this notebook: without it a
    # prefix is a string match, and one notebook id is a prefix of nothing else only
    # by luck.
    assert storage.prefixes == [f"{notebook_id}/"]


@pytest.mark.asyncio
async def test_the_row_survives_when_qdrant_refuses(
    settings: Settings, session: AsyncSession
) -> None:
    """External stores first: a failed drop must leave the notebook deletable again.

    If the row were committed first, these points would have no name left in Postgres
    and no request could ever reach them.
    """
    vector_store = FakeVectorStore(fails=True)
    storage = FakeStorage()

    async with _client_with(settings, session, vector_store, storage) as client:
        notebook_id = await create_notebook(client)

        with pytest.raises(RuntimeError):
            await client.delete(f"/notebooks/{notebook_id}", headers=auth_header(OWNER))

    session.expunge_all()
    assert await session.get(Notebook, uuid.UUID(notebook_id)) is not None
