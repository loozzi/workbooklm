# /tests/integration/test_notebook_cascade_e2e.py
"""DELETE /notebooks/{id} leaves no orphan behind, against a real Qdrant and MinIO.

Run `docker compose --env-file src/.env -f docker/docker-compose-dev.yaml up -d qdrant
minio` first. Without either the whole file skips instead of failing.

The unit test pins which calls the handler makes; only the real engines can show the
result — that the points are *gone* rather than merely unreachable through a filter,
and that the bytes left the bucket. Postgres is still SQLite here (the row is not what
is under test), so the route runs with `get_session` overridden and the two store
dependencies pointing at the live services.

The orphan check deliberately does not look inside the notebook's own collection and
stop there: it sweeps **every** collection on the server for points stamped with the
deleted notebook_id. A cascade that dropped the right collection while an earlier
mis-stamped write left points in a neighbour's would pass the narrow check and fail
this one, which is exactly the failure the task is about.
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
from api.dependencies import get_session, get_storage, get_vector_store
from config import Settings, StorageSettings, get_settings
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
OWNER = "cascade-owner@example.com"


@pytest.fixture
async def vector_store() -> AsyncIterator[VectorStore]:
    """A live store whose collections are dropped afterwards, whatever the test did.

    The prefix is unique per run so a failed test cannot leave a collection that the
    next run's orphan sweep would then read as an orphan.
    """
    store = VectorStore(
        url=live_settings.qdrant.url,
        api_key=live_settings.qdrant.api_key,
        collection_prefix=f"test_cascade_{uuid.uuid4().hex[:8]}_",
    )
    async with store:
        yield store
        for collection in (await store.client.get_collections()).collections:
            if collection.name.startswith(store.collection_prefix):
                await store.client.delete_collection(collection_name=collection.name)


@pytest.fixture
async def storage() -> AsyncIterator[ObjectStorage]:
    """A live store in a bucket of its own, so dev data is never in range."""
    scoped: StorageSettings = live_settings.storage.model_copy(
        update={"bucket": f"test-cascade-{uuid.uuid4().hex[:8]}"}
    )
    async with ObjectStorage(scoped) as store:
        yield store
        await store.delete_prefix("")
        # boto3 is synchronous; the class wraps its own calls, this one is ours.
        await asyncio.to_thread(store.client.delete_bucket, Bucket=store.bucket)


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
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


def chunks_for(source_id: uuid.UUID, count: int) -> list[Chunk]:
    return [
        Chunk(
            source_id=source_id,
            source_type="text",
            chunk_index=index,
            text=f"chunk {index}",
            section_path=[],
        )
        for index in range(count)
    ]


async def fill(
    vector_store: VectorStore, storage: ObjectStorage, notebook_id: str
) -> uuid.UUID:
    """Give a notebook two sources' worth of points and one blob each."""
    await vector_store.ensure_collection(notebook_id, DENSE_SIZE)
    for _ in range(2):
        source_id = uuid.uuid4()
        chunks = chunks_for(source_id, 3)
        await vector_store.upsert_chunks(
            notebook_id, chunks, [[1.0, 0.0] for _ in chunks]
        )
        await storage.put(
            ObjectStorage.key_for(notebook_id, source_id, "note.txt"), b"bytes"
        )
    return source_id


async def points_stamped_with(vector_store: VectorStore, notebook_id: str) -> int:
    """How many points anywhere on the server still carry this notebook_id.

    Every collection is swept, not just the notebook's own: this is the orphan count,
    and an orphan that sat in the wrong collection would still be an orphan.
    """
    total = 0
    collections = (await vector_store.client.get_collections()).collections
    for collection in collections:
        if not collection.name.startswith(vector_store.collection_prefix):
            continue
        count = await vector_store.client.count(
            collection_name=collection.name,
            count_filter=models.Filter(
                must=[
                    models.FieldCondition(
                        key="notebook_id",
                        match=models.MatchValue(value=str(notebook_id)),
                    )
                ]
            ),
            exact=True,
        )
        total += count.count
    return total


async def create_notebook(client: AsyncClient, name: str) -> str:
    response = await client.post("/notebooks", json={"name": name}, headers=auth_header(OWNER))
    assert response.status_code == 201
    return response.json()["id"]


async def test_deleting_a_notebook_leaves_zero_orphans(
    client: AsyncClient, vector_store: VectorStore, storage: ObjectStorage
) -> None:
    doomed = await create_notebook(client, "Doomed")
    await fill(vector_store, storage, doomed)
    assert await points_stamped_with(vector_store, doomed) == 6
    assert await storage.delete_prefix("no-such-prefix/") == 0  # bucket is real, not stubbed

    response = await client.delete(f"/notebooks/{doomed}", headers=auth_header(OWNER))

    assert response.status_code == 204
    assert await points_stamped_with(vector_store, doomed) == 0
    assert await vector_store.client.collection_exists(vector_store.collection_name(doomed))\
        is False
    keys = storage.client.list_objects_v2(
        Bucket=storage.bucket, Prefix=ObjectStorage.prefix_for(doomed)
    )
    assert keys.get("KeyCount") == 0


async def test_deleting_a_notebook_spares_its_neighbour(
    client: AsyncClient, vector_store: VectorStore, storage: ObjectStorage
) -> None:
    """The cascade is scoped: one owner's second notebook is untouched."""
    doomed = await create_notebook(client, "Doomed")
    kept = await create_notebook(client, "Kept")
    await fill(vector_store, storage, doomed)
    await fill(vector_store, storage, kept)

    response = await client.delete(f"/notebooks/{doomed}", headers=auth_header(OWNER))

    assert response.status_code == 204
    assert await points_stamped_with(vector_store, kept) == 6
    kept_keys = storage.client.list_objects_v2(
        Bucket=storage.bucket, Prefix=ObjectStorage.prefix_for(kept)
    )
    assert kept_keys.get("KeyCount") == 2


async def test_deleting_a_notebook_that_never_ingested_anything(client: AsyncClient) -> None:
    """No collection, no blobs — the delete still returns 204 rather than 500."""
    empty = await create_notebook(client, "Empty")

    response = await client.delete(f"/notebooks/{empty}", headers=auth_header(OWNER))

    assert response.status_code == 204
