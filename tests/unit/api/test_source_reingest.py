# /tests/unit/api/test_source_reingest.py
"""Re-ingesting a source: which states allow it, and what it enqueues.

A source can be re-ingested from any *terminal* state. `failed` is the obvious one;
`processed` is the one D32 exists for — re-running a source under a different chunker
or chunk_size is a supported operation, and the trim after the upsert is what keeps
the old tail out of Qdrant. `pending` and `processing` are refused: the job is
already in flight, and a second one would race the first.
"""

import uuid
from collections.abc import AsyncIterator

import pytest
from conftest import auth_header
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from api.app import create_app
from api.dependencies import get_queue, get_session
from config import Settings
from models.source import Source, SourceStatus, SourceType

OWNER = "reingest-owner@example.com"
STRANGER = "reingest-stranger@example.com"


class FakeQueue:
    """Records enqueued jobs instead of talking to Redis."""

    def __init__(self) -> None:
        self.jobs: list[tuple[str, dict]] = []

    async def enqueue_job(self, func_name: str, **kwargs: object) -> None:
        self.jobs.append((func_name, kwargs))


@pytest.fixture
async def queue() -> FakeQueue:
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
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


async def a_source(
    client: AsyncClient, session: AsyncSession, status: SourceStatus, **fields: object
) -> Source:
    response = await client.post(
        "/notebooks", json={"name": "Sourced"}, headers=auth_header(OWNER)
    )
    notebook_id = response.json()["id"]
    source = Source(
        notebook_id=uuid.UUID(notebook_id),
        filename="note.txt",
        source_type=SourceType.TEXT,
        status=status,
        content_hash=uuid.uuid4().hex * 2,
        file_size_bytes=5,
        storage_key=f"{notebook_id}/{uuid.uuid4()}/note.txt",
        **fields,
    )
    session.add(source)
    await session.commit()
    return source


@pytest.mark.asyncio
async def test_a_failed_source_goes_back_to_pending_and_loses_its_error(
    client: AsyncClient, session: AsyncSession, queue: FakeQueue
) -> None:
    source = await a_source(
        client, session, SourceStatus.FAILED, error_message="unreadable pdf"
    )

    response = await client.post(
        f"/sources/{source.id}/reingest", headers=auth_header(OWNER)
    )

    assert response.status_code == 202
    assert response.json()["status"] == "pending"
    assert queue.jobs == [("ingest_source", {"source_id": str(source.id)})]
    # The stale reason must go with the retry, or the UI shows yesterday's error
    # beside today's spinner.
    assert source.error_message is None


@pytest.mark.asyncio
async def test_a_processed_source_can_be_reingested(
    client: AsyncClient, session: AsyncSession, queue: FakeQueue
) -> None:
    """The D32 case: a new chunker over a source that already succeeded."""
    source = await a_source(client, session, SourceStatus.PROCESSED, chunk_count=9)

    response = await client.post(
        f"/sources/{source.id}/reingest", headers=auth_header(OWNER)
    )

    assert response.status_code == 202
    assert source.status is SourceStatus.PENDING
    assert len(queue.jobs) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("in_flight", [SourceStatus.PENDING, SourceStatus.PROCESSING])
async def test_a_source_already_in_flight_is_refused(
    client: AsyncClient, session: AsyncSession, queue: FakeQueue, in_flight: SourceStatus
) -> None:
    """Two jobs for one source would race each other's writes."""
    source = await a_source(client, session, in_flight)

    response = await client.post(
        f"/sources/{source.id}/reingest", headers=auth_header(OWNER)
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "SOURCE_IN_PROGRESS"
    assert queue.jobs == []


@pytest.mark.asyncio
async def test_reingesting_another_users_source_is_a_404(
    client: AsyncClient, session: AsyncSession, queue: FakeQueue
) -> None:
    source = await a_source(client, session, SourceStatus.FAILED)

    response = await client.post(
        f"/sources/{source.id}/reingest", headers=auth_header(STRANGER)
    )

    assert response.status_code == 404
    assert queue.jobs == []
