# /tests/unit/api/test_source_add_url.py
"""Submitting a web page as a source: `POST /notebooks/{id}/add-url` (D22-D24).

The request never fetches. It validates and normalizes the URL, dedupes on the hash
of the normalized string, writes a `pending` row with a reserved storage key and no
object behind it, and enqueues — the worker does the fetch. So storage here must stay
untouched, and the queue must see exactly one job.
"""

import hashlib
import uuid
from collections.abc import AsyncIterator

import pytest
from conftest import auth_header
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from api.app import create_app
from api.dependencies import get_queue, get_session, get_storage
from config import IngestionSettings, Settings
from services.sources import MAX_URL_CHARS, InvalidUrl, normalize_url

OWNER = "url-owner@example.com"
STRANGER = "url-stranger@example.com"


# ── normalization: the definition of "this link is already in the notebook" ──


@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("HTTPS://Example.COM/a", "https://example.com/a"),
        ("https://example.com:443/a", "https://example.com/a"),
        ("http://example.com:80/a", "http://example.com/a"),
        ("https://example.com:8443/a", "https://example.com:8443/a"),
        ("https://example.com/article#section-2", "https://example.com/article"),
        ("https://example.com/article/", "https://example.com/article"),
        ("https://example.com/", "https://example.com"),
        ("https://example.com", "https://example.com"),
        ("https://example.com/a?utm_source=x&id=7", "https://example.com/a?id=7"),
        ("https://example.com/a?fbclid=1&gclid=2&mc_eid=3&UTM_Medium=4", "https://example.com/a"),
        ("https://example.com/a?b=2&a=1", "https://example.com/a?a=1&b=2"),
        ("https://example.com/a?a=2&a=1", "https://example.com/a?a=2&a=1"),
        ("https://example.com/a?q=", "https://example.com/a?q="),
        ("  https://example.com/a  ", "https://example.com/a"),
        ("https://[2001:DB8::1]:443/a", "https://[2001:db8::1]/a"),
        ("https://vi.wikipedia.org/wiki/Vi%E1%BB%87t_Nam", "https://vi.wikipedia.org/wiki/Vi%E1%BB%87t_Nam"),
    ],
)
def test_normalization_rules(raw: str, normalized: str) -> None:
    assert normalize_url(raw) == normalized


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "example.com/article",  # no scheme
        "ftp://example.com/file",
        "javascript:alert(1)",
        "file:///etc/passwd",
        "https://",  # no host
        "https://user:secret@example.com/a",  # credentials would be stored and shown
        "https://example.com:99999/a",  # port out of range
        "https://example.com/" + "a" * MAX_URL_CHARS,
    ],
)
def test_invalid_urls_are_refused(raw: str) -> None:
    with pytest.raises(InvalidUrl):
        normalize_url(raw)


# ── the endpoint ──────────────────────────────────────────────────────────────


class FakeStorage:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    async def put(self, key: str, data: bytes, content_type: str | None = None) -> None:
        self.objects[key] = data

    async def delete(self, key: str) -> None:
        self.objects.pop(key, None)


class FakeQueue:
    def __init__(self) -> None:
        self.jobs: list[tuple[str, dict]] = []

    async def enqueue_job(self, func_name: str, **kwargs: object) -> None:
        self.jobs.append((func_name, kwargs))


@pytest.fixture
def settings(settings: Settings) -> Settings:
    return settings.model_copy(update={"ingestion": IngestionSettings(max_sources_per_notebook=2)})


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


async def a_notebook(client: AsyncClient, owner: str = OWNER) -> str:
    response = await client.post("/notebooks", json={"name": "Links"}, headers=auth_header(owner))
    return response.json()["id"]


async def add_url(client: AsyncClient, notebook_id: str, url: str, owner: str = OWNER):
    return await client.post(
        f"/notebooks/{notebook_id}/add-url", json={"url": url}, headers=auth_header(owner)
    )


@pytest.mark.asyncio
async def test_a_url_becomes_a_pending_web_source_and_one_job(
    client: AsyncClient, storage: FakeStorage, queue: FakeQueue
) -> None:
    notebook_id = await a_notebook(client)

    response = await add_url(client, notebook_id, "HTTPS://Example.com/Article/?utm_source=x#top")

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "pending"
    source = (await client.get(f"/sources/{body['source_id']}", headers=auth_header(OWNER))).json()
    normalized = "https://example.com/Article"
    assert source["source_type"] == "web"
    assert source["filename"] == normalized
    assert source["content_hash"] == hashlib.sha256(normalized.encode()).hexdigest()
    assert source["file_size_bytes"] == 0
    # Nothing is fetched or stored at submit time: the worker does both.
    assert storage.objects == {}
    assert queue.jobs == [("ingest_source", {"source_id": body["source_id"]})]


@pytest.mark.asyncio
async def test_the_same_link_twice_is_a_conflict(client: AsyncClient, queue: FakeQueue) -> None:
    notebook_id = await a_notebook(client)
    await add_url(client, notebook_id, "https://example.com/a?b=2&a=1")

    response = await add_url(client, notebook_id, "https://EXAMPLE.com:443/a/?a=1&b=2&utm_campaign=z")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "SOURCE_DUPLICATE"
    assert len(queue.jobs) == 1


@pytest.mark.asyncio
async def test_the_same_link_in_another_notebook_is_fine(client: AsyncClient) -> None:
    first, second = await a_notebook(client), await a_notebook(client)
    await add_url(client, first, "https://example.com/a")

    response = await add_url(client, second, "https://example.com/a")

    assert response.status_code == 202


@pytest.mark.asyncio
async def test_an_invalid_url_is_a_422_and_writes_nothing(
    client: AsyncClient, queue: FakeQueue
) -> None:
    notebook_id = await a_notebook(client)

    response = await add_url(client, notebook_id, "ftp://example.com/file")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "SOURCE_INVALID_URL"
    listing = await client.get(f"/notebooks/{notebook_id}/sources", headers=auth_header(OWNER))
    assert listing.json()["total"] == 0
    assert queue.jobs == []


@pytest.mark.asyncio
async def test_the_per_notebook_source_limit_applies_to_links(client: AsyncClient) -> None:
    notebook_id = await a_notebook(client)
    await add_url(client, notebook_id, "https://example.com/1")
    await add_url(client, notebook_id, "https://example.com/2")

    response = await add_url(client, notebook_id, "https://example.com/3")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "SOURCE_LIMIT_REACHED"


@pytest.mark.asyncio
async def test_another_users_notebook_is_a_404(client: AsyncClient, queue: FakeQueue) -> None:
    notebook_id = await a_notebook(client, owner=STRANGER)

    response = await add_url(client, notebook_id, "https://example.com/a")

    assert response.status_code == 404
    assert queue.jobs == []


@pytest.mark.asyncio
async def test_an_unknown_notebook_is_a_404(client: AsyncClient) -> None:
    response = await add_url(client, str(uuid.uuid4()), "https://example.com/a")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOTEBOOK_NOT_FOUND"


@pytest.mark.asyncio
async def test_a_page_not_fetched_yet_cannot_be_downloaded(client: AsyncClient) -> None:
    """The storage key is only reserved until the worker archives the page."""
    notebook_id = await a_notebook(client)
    source_id = (await add_url(client, notebook_id, "https://example.com/a")).json()["source_id"]

    response = await client.get(f"/sources/{source_id}/download", headers=auth_header(OWNER))

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "SOURCE_UNAVAILABLE"
