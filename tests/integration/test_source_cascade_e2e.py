# /tests/integration/test_source_cascade_e2e.py
"""DELETE /sources/{id} removes one source's points without touching its neighbours.

Run `docker compose --env-file src/.env -f docker/docker-compose-dev.yaml up -d qdrant
minio` first. Without either the whole file skips instead of failing.

A notebook delete can drop the whole collection, which is hard to get wrong. A source
delete cannot: it has to reach exactly the points of one source *inside* a collection
its neighbours are still using, through the same `_scope_filter` a search uses. The
unit test pins that the route asks for it; only a real engine shows that the filter
selects what it claims — that a UUID payload index matches the stamped string, and
that the sibling's points and files are still there afterwards.
"""

import asyncio
import socket
import uuid
from collections.abc import AsyncIterator
from urllib.parse import urlparse

import pytest
from conftest import auth_header
from httpx import ASGITransport, AsyncClient
from qdrant_client import models
from sqlalchemy.ext.asyncio import AsyncSession

from api.app import create_app
from api.dependencies import get_queue, get_session, get_storage, get_vector_store
from config import Settings, StorageSettings, get_settings
from models.source import Source, SourceStatus, SourceType
from rag.retrieval.vector_store import VectorStore
from rag.schemas import Chunk
from services.storage import ObjectStorage


def _reachable(url: str | None) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    host = parsed.hostname or "localhost"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


live_settings = get_settings()

if not _reachable(live_settings.qdrant.url):
    pytest.skip("Qdrant is not reachable", allow_module_level=True)
if not _reachable(live_settings.storage.endpoint):
    pytest.skip("Object storage is not reachable", allow_module_level=True)


DENSE_SIZE = 2
CHUNKS_PER_SOURCE = 3
OWNER = "source-cascade@example.com"


@pytest.fixture
async def vector_store() -> AsyncIterator[VectorStore]:
    store = VectorStore(
        url=live_settings.qdrant.url,
        api_key=live_settings.qdrant.api_key,
        collection_prefix=f"test_srccascade_{uuid.uuid4().hex[:8]}_",
    )
    async with store:
        yield store
        for collection in (await store.client.get_collections()).collections:
            if collection.name.startswith(store.collection_prefix):
                await store.client.delete_collection(collection_name=collection.name)


@pytest.fixture
async def storage() -> AsyncIterator[ObjectStorage]:
    scoped: StorageSettings = live_settings.storage.model_copy(
        update={"bucket": f"test-srccascade-{uuid.uuid4().hex[:8]}"}
    )
    async with ObjectStorage(scoped) as store:
        yield store
        await store.delete_prefix("")
        await asyncio.to_thread(store.client.delete_bucket, Bucket=store.bucket)


class _NullQueue:
    """Swallows the starter-question refresh a delete enqueues; Redis is not under test."""

    async def enqueue_job(self, func_name: str, **kwargs: object) -> None:
        return None


@pytest.fixture
async def client(
    settings: Settings,
    session: AsyncSession,
    vector_store: VectorStore,
    storage: ObjectStorage,
) -> AsyncIterator[AsyncClient]:
    app = create_app(settings)

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = _session_override
    app.dependency_overrides[get_vector_store] = lambda: vector_store
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_queue] = lambda: _NullQueue()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


async def a_source(
    session: AsyncSession,
    vector_store: VectorStore,
    storage: ObjectStorage,
    notebook_id: str,
    filename: str,
) -> Source:
    """A source row, its points in the notebook's collection, and its file."""
    source = Source(
        notebook_id=uuid.UUID(notebook_id),
        filename=filename,
        source_type=SourceType.TEXT,
        status=SourceStatus.PROCESSED,
        content_hash=uuid.uuid4().hex * 2,
        file_size_bytes=5,
        storage_key="",
        chunk_count=CHUNKS_PER_SOURCE,
    )
    session.add(source)
    await session.commit()

    source.storage_key = ObjectStorage.key_for(notebook_id, source.id, filename)
    await session.commit()

    chunks = [
        Chunk(
            source_id=source.id,
            source_type="text",
            chunk_index=index,
            text=f"{filename} chunk {index}",
            section_path=[],
        )
        for index in range(CHUNKS_PER_SOURCE)
    ]
    await vector_store.ensure_collection(notebook_id, DENSE_SIZE)
    await vector_store.upsert_chunks(notebook_id, chunks, [[1.0, 0.0] for _ in chunks])
    await storage.put(source.storage_key, b"bytes")
    return source


async def points_of(vector_store: VectorStore, notebook_id: str, source_id: uuid.UUID) -> int:
    count = await vector_store.client.count(
        collection_name=vector_store.collection_name(notebook_id),
        count_filter=models.Filter(
            must=[
                models.FieldCondition(
                    key="source_id", match=models.MatchValue(value=str(source_id))
                )
            ]
        ),
        exact=True,
    )
    return count.count


async def a_notebook(client: AsyncClient) -> str:
    response = await client.post(
        "/notebooks", json={"name": "Two sources"}, headers=auth_header(OWNER)
    )
    assert response.status_code == 201
    return response.json()["id"]


async def test_deleting_one_source_spares_the_others_in_the_collection(
    client: AsyncClient,
    session: AsyncSession,
    vector_store: VectorStore,
    storage: ObjectStorage,
) -> None:
    notebook_id = await a_notebook(client)
    doomed = await a_source(session, vector_store, storage, notebook_id, "doomed.txt")
    kept = await a_source(session, vector_store, storage, notebook_id, "kept.txt")
    assert await points_of(vector_store, notebook_id, doomed.id) == CHUNKS_PER_SOURCE

    response = await client.delete(f"/sources/{doomed.id}", headers=auth_header(OWNER))

    assert response.status_code == 204
    assert await points_of(vector_store, notebook_id, doomed.id) == 0
    # The neighbour is the whole point: a filter that over-reaches would empty this too.
    assert await points_of(vector_store, notebook_id, kept.id) == CHUNKS_PER_SOURCE
    assert await storage.exists(kept.storage_key) is True
    assert await storage.exists(doomed.storage_key) is False


async def test_the_collection_survives_its_last_source(
    client: AsyncClient,
    session: AsyncSession,
    vector_store: VectorStore,
    storage: ObjectStorage,
) -> None:
    """A source delete is a point delete, never a drop — the notebook still exists."""
    notebook_id = await a_notebook(client)
    only = await a_source(session, vector_store, storage, notebook_id, "only.txt")

    response = await client.delete(f"/sources/{only.id}", headers=auth_header(OWNER))

    assert response.status_code == 204
    assert (
        await vector_store.client.collection_exists(
            collection_name=vector_store.collection_name(notebook_id)
        )
        is True
    )
    assert await points_of(vector_store, notebook_id, only.id) == 0
