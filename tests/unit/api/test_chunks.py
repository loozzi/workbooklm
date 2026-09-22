# /tests/unit/api/test_chunks.py
"""`GET /notebooks/{id}/chunks`: the passage behind a citation.

The vector store is a fake that records what it was asked — the notebook scoping
itself is proven against a real Qdrant in `tests/integration/test_notebook_scoping.py`.
What is pinned here is the HTTP contract: who may ask, how many IDs, and the shape.
"""

import uuid
from collections.abc import AsyncIterator

import pytest
from conftest import auth_header
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from api.app import create_app
from api.dependencies import get_session, get_vector_store
from api.routes.chunks import MAX_CHUNK_IDS
from config import Settings
from rag.schemas import Chunk

OWNER = "chunks-owner@example.com"
STRANGER = "chunks-stranger@example.com"
SOURCE = uuid.UUID("22222222-2222-2222-2222-222222222222")


def a_chunk(index: int) -> Chunk:
    return Chunk(
        source_id=SOURCE,
        source_type="pdf",
        chunk_index=index,
        text=f"Passage {index}.",
        section_path=["Guide", "Indexing"],
        page_number=index + 1,
        char_start=0,
        char_end=10,
    )


class FakeVectorStore:
    def __init__(self, chunks: list[Chunk]) -> None:
        self._by_id = {chunk.point_id: chunk for chunk in chunks}
        self.calls: list[tuple[uuid.UUID, list[uuid.UUID]]] = []

    async def get_chunks(self, notebook_id, chunk_ids):
        self.calls.append((notebook_id, list(chunk_ids)))
        return [self._by_id[i] for i in chunk_ids if i in self._by_id]


@pytest.fixture
def store() -> FakeVectorStore:
    return FakeVectorStore([a_chunk(0), a_chunk(1)])


@pytest.fixture
async def client(
    settings: Settings, session: AsyncSession, store: FakeVectorStore
) -> AsyncIterator[AsyncClient]:
    app = create_app(settings)

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = _session_override
    app.dependency_overrides[get_vector_store] = lambda: store
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def a_notebook(client: AsyncClient, owner: str = OWNER) -> str:
    response = await client.post("/notebooks", json={"name": "Cited"}, headers=auth_header(owner))
    return response.json()["id"]


def ids_query(*ids: uuid.UUID) -> str:
    return "&".join(f"ids={i}" for i in ids)


@pytest.mark.asyncio
async def test_chunks_come_back_in_the_order_asked_with_their_location(
    client: AsyncClient, store: FakeVectorStore
) -> None:
    notebook_id = await a_notebook(client)
    first, second = a_chunk(0), a_chunk(1)

    response = await client.get(
        f"/notebooks/{notebook_id}/chunks?{ids_query(second.point_id, first.point_id)}",
        headers=auth_header(OWNER),
    )

    assert response.status_code == 200
    items = response.json()["items"]
    assert [item["chunk_id"] for item in items] == [str(second.point_id), str(first.point_id)]
    assert items[0] == {
        "chunk_id": str(second.point_id),
        "source_id": str(SOURCE),
        "source_type": "pdf",
        "chunk_index": 1,
        "text": "Passage 1.",
        "section_path": ["Guide", "Indexing"],
        "page_number": 2,
        "url": None,
    }
    # Scoped by the notebook in the URL — the store is never asked about another.
    assert store.calls[0][0] == uuid.UUID(notebook_id)


@pytest.mark.asyncio
async def test_an_id_with_no_chunk_is_absent_not_an_error(client: AsyncClient) -> None:
    notebook_id = await a_notebook(client)

    response = await client.get(
        f"/notebooks/{notebook_id}/chunks?{ids_query(uuid.uuid4(), a_chunk(0).point_id)}",
        headers=auth_header(OWNER),
    )

    assert response.status_code == 200
    assert [item["chunk_index"] for item in response.json()["items"]] == [0]


@pytest.mark.asyncio
async def test_no_ids_or_too_many_is_a_422(client: AsyncClient) -> None:
    notebook_id = await a_notebook(client)

    none = await client.get(f"/notebooks/{notebook_id}/chunks", headers=auth_header(OWNER))
    too_many = await client.get(
        f"/notebooks/{notebook_id}/chunks?"
        + ids_query(*(uuid.uuid4() for _ in range(MAX_CHUNK_IDS + 1))),
        headers=auth_header(OWNER),
    )

    assert none.status_code == 422
    assert too_many.status_code == 422


@pytest.mark.asyncio
async def test_another_users_notebook_is_a_404_and_reads_nothing(
    client: AsyncClient, store: FakeVectorStore
) -> None:
    notebook_id = await a_notebook(client, owner=STRANGER)

    response = await client.get(
        f"/notebooks/{notebook_id}/chunks?{ids_query(a_chunk(0).point_id)}",
        headers=auth_header(OWNER),
    )

    assert response.status_code == 404
    assert store.calls == []


@pytest.mark.asyncio
async def test_asking_requires_a_token(client: AsyncClient) -> None:
    notebook_id = await a_notebook(client)

    response = await client.get(f"/notebooks/{notebook_id}/chunks?{ids_query(uuid.uuid4())}")

    assert response.status_code == 401
