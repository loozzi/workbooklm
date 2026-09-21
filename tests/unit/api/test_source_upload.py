# /tests/unit/api/test_source_upload.py
"""Uploading a source: every rule the endpoint enforces before a job is enqueued.

Written as the net under the intake refactor — the behavior here is what must not
change when the validation moves out of the route body and into a service.

Storage and the queue are fakes: what matters is *that* the bytes were written under
the source's own key and *that* exactly one job was enqueued, neither of which needs
MinIO or Redis to be true.
"""

import uuid
from collections.abc import AsyncIterator

import pytest
from conftest import auth_header
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from api.app import create_app
from api.dependencies import get_queue, get_session, get_storage
from config import IngestionSettings, Settings

OWNER = "upload-owner@example.com"


class FakeStorage:
    def __init__(self, *, fails: bool = False) -> None:
        self.objects: dict[str, bytes] = {}
        self.deleted: list[str] = []
        self.fails = fails

    async def put(self, key: str, data: bytes, content_type: str | None = None) -> None:
        if self.fails:
            raise RuntimeError("minio is down")
        self.objects[key] = data

    async def delete(self, key: str) -> None:
        self.deleted.append(key)
        self.objects.pop(key, None)


class FakeQueue:
    def __init__(self) -> None:
        self.jobs: list[tuple[str, dict]] = []

    async def enqueue_job(self, func_name: str, **kwargs: object) -> None:
        self.jobs.append((func_name, kwargs))


@pytest.fixture
def settings(settings: Settings) -> Settings:
    """The shared settings, narrowed so the limits are reachable in a test."""
    return settings.model_copy(
        update={
            "ingestion": IngestionSettings(max_file_size_mb=1, max_sources_per_notebook=2)
        }
    )


@pytest.fixture
def storage() -> FakeStorage:
    return FakeStorage()


@pytest.fixture
def queue() -> FakeQueue:
    return FakeQueue()


@pytest.fixture
async def client(
    settings: Settings, session: AsyncSession, storage: FakeStorage, queue: FakeQueue
) -> AsyncIterator[AsyncClient]:
    app = create_app(settings)

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = _session_override
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_queue] = lambda: queue
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


async def a_notebook(client: AsyncClient) -> str:
    response = await client.post(
        "/notebooks", json={"name": "Uploads"}, headers=auth_header(OWNER)
    )
    return response.json()["id"]


async def upload(
    client: AsyncClient,
    notebook_id: str,
    *,
    filename: str = "note.txt",
    content: bytes = b"hello there",
    content_type: str = "text/plain",
):
    return await client.post(
        f"/notebooks/{notebook_id}/sources",
        files={"file": (filename, content, content_type)},
        headers=auth_header(OWNER),
    )


@pytest.mark.asyncio
async def test_a_good_upload_stores_the_bytes_and_enqueues_one_job(
    client: AsyncClient, storage: FakeStorage, queue: FakeQueue
) -> None:
    notebook_id = await a_notebook(client)

    response = await upload(client, notebook_id)

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "pending"
    # The key is namespaced by notebook and source, which is what makes both cascade
    # deletes a prefix delete rather than a lookup.
    key = next(iter(storage.objects))
    assert key.startswith(f"{notebook_id}/{body['source_id']}/")
    assert storage.objects[key] == b"hello there"
    assert queue.jobs == [("ingest_source", {"source_id": body["source_id"]})]


@pytest.mark.asyncio
async def test_a_file_over_the_limit_is_refused_before_anything_is_stored(
    client: AsyncClient, storage: FakeStorage, queue: FakeQueue
) -> None:
    notebook_id = await a_notebook(client)

    response = await upload(client, notebook_id, content=b"x" * (1024 * 1024 + 1))

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "SOURCE_TOO_LARGE"
    assert storage.objects == {}
    assert queue.jobs == []


@pytest.mark.asyncio
async def test_an_unsupported_extension_is_refused(
    client: AsyncClient, storage: FakeStorage
) -> None:
    """Judged by filename, never by the client-supplied content type."""
    notebook_id = await a_notebook(client)

    response = await upload(
        client, notebook_id, filename="virus.exe", content_type="text/plain"
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "SOURCE_UNSUPPORTED_TYPE"
    assert storage.objects == {}


@pytest.mark.asyncio
async def test_the_same_content_twice_in_one_notebook_is_a_conflict(
    client: AsyncClient, queue: FakeQueue
) -> None:
    notebook_id = await a_notebook(client)
    assert (await upload(client, notebook_id)).status_code == 202

    response = await upload(client, notebook_id, filename="copy.txt")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "SOURCE_DUPLICATE"
    assert len(queue.jobs) == 1


@pytest.mark.asyncio
async def test_the_same_content_in_another_notebook_is_fine(client: AsyncClient) -> None:
    """Dedupe is per notebook (D18): two users may hold the same document."""
    first, second = await a_notebook(client), await a_notebook(client)
    assert (await upload(client, first)).status_code == 202

    assert (await upload(client, second)).status_code == 202


@pytest.mark.asyncio
async def test_the_per_notebook_source_limit_is_enforced(client: AsyncClient) -> None:
    notebook_id = await a_notebook(client)
    for index in range(2):
        assert (await upload(client, notebook_id, content=f"{index}".encode())).status_code == 202

    response = await upload(client, notebook_id, content=b"one too many")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "SOURCE_LIMIT_REACHED"


@pytest.mark.asyncio
async def test_a_storage_failure_leaves_no_row_and_no_job(
    settings: Settings, session: AsyncSession, queue: FakeQueue
) -> None:
    """The upload is all-or-nothing from the client's side."""
    app = create_app(settings)

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = _session_override
    app.dependency_overrides[get_storage] = lambda: FakeStorage(fails=True)
    app.dependency_overrides[get_queue] = lambda: queue

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        notebook_id = await a_notebook(client)
        response = await upload(client, notebook_id)

        assert response.status_code == 500
        assert response.json()["error"]["code"] == "SOURCE_UPLOAD_FAILED"
        assert queue.jobs == []

        listed = await client.get(
            f"/notebooks/{notebook_id}/sources", headers=auth_header(OWNER)
        )
        assert listed.json()["total"] == 0


@pytest.mark.asyncio
async def test_uploading_to_another_users_notebook_is_a_404(
    client: AsyncClient, storage: FakeStorage
) -> None:
    notebook_id = await a_notebook(client)

    response = await client.post(
        f"/notebooks/{notebook_id}/sources",
        files={"file": ("note.txt", b"hello", "text/plain")},
        headers=auth_header("upload-stranger@example.com"),
    )

    assert response.status_code == 404
    assert storage.objects == {}


@pytest.mark.asyncio
async def test_an_unknown_notebook_is_a_404(client: AsyncClient) -> None:
    response = await upload(client, str(uuid.uuid4()))

    assert response.status_code == 404
