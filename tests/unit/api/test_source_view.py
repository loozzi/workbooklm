# /tests/unit/api/test_source_view.py
"""`GET /sources/{id}/download?inline=true`: the viewer's variant of a download.

What is pinned is the type each stored object is signed to be shown as — decided by
the object's suffix, because a web source can be archived as HTML or as Markdown —
and that a plain download is signed exactly as before. The signing itself is a fake
that records its arguments; whether MinIO honours them is tests/integration's job.
"""

import uuid
from collections.abc import AsyncIterator

import pytest
from conftest import auth_header
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from api.app import create_app
from api.dependencies import get_session, get_storage
from config import Settings
from models.source import Source, SourceStatus, SourceType

OWNER = "viewer-owner@example.com"
STRANGER = "viewer-stranger@example.com"


class SigningStorage:
    def __init__(self) -> None:
        self.signed: list[tuple[str, str | None]] = []

    async def presigned_url(self, key: str, *, inline_as: str | None = None) -> str:
        self.signed.append((key, inline_as))
        return f"http://store.test/{key}"


@pytest.fixture
def storage() -> SigningStorage:
    return SigningStorage()


@pytest.fixture
async def client(
    settings: Settings, session: AsyncSession, storage: SigningStorage
) -> AsyncIterator[AsyncClient]:
    app = create_app(settings)

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = _session_override
    app.dependency_overrides[get_storage] = lambda: storage
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


async def a_source(
    client: AsyncClient, session: AsyncSession, leaf: str, source_type: SourceType
) -> Source:
    response = await client.post("/notebooks", json={"name": "Viewed"}, headers=auth_header(OWNER))
    notebook_id = uuid.UUID(response.json()["id"])
    source = Source(
        notebook_id=notebook_id,
        filename=leaf,
        source_type=source_type,
        status=SourceStatus.PROCESSED,
        content_hash=uuid.uuid4().hex * 2,
        file_size_bytes=10,
        storage_key=f"{notebook_id}/{uuid.uuid4()}/{leaf}",
    )
    session.add(source)
    await session.commit()
    return source


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("leaf", "source_type", "shown_as"),
    [
        ("paper.pdf", SourceType.PDF, "application/pdf"),
        ("notes.txt", SourceType.TEXT, "text/plain; charset=utf-8"),
        ("README.MD", SourceType.TEXT, "text/markdown; charset=utf-8"),
        ("source.html", SourceType.WEB, "text/html; charset=utf-8"),
        # A page fetched through a reader service is archived as Markdown, and must
        # not be served as HTML just because it is a web source.
        ("source.md", SourceType.WEB, "text/markdown; charset=utf-8"),
    ],
)
async def test_inline_signs_the_type_the_stored_object_is_shown_as(
    client: AsyncClient,
    session: AsyncSession,
    storage: SigningStorage,
    leaf: str,
    source_type: SourceType,
    shown_as: str,
) -> None:
    source = await a_source(client, session, leaf, source_type)

    response = await client.get(
        f"/sources/{source.id}/download", params={"inline": "true"}, headers=auth_header(OWNER)
    )

    assert response.status_code == 307
    assert response.headers["location"] == f"http://store.test/{source.storage_key}"
    assert storage.signed == [(source.storage_key, shown_as)]


@pytest.mark.asyncio
async def test_a_plain_download_signs_no_overrides(
    client: AsyncClient, session: AsyncSession, storage: SigningStorage
) -> None:
    source = await a_source(client, session, "paper.pdf", SourceType.PDF)

    await client.get(f"/sources/{source.id}/download", headers=auth_header(OWNER))

    assert storage.signed == [(source.storage_key, None)]


@pytest.mark.asyncio
async def test_another_users_source_cannot_be_viewed(
    client: AsyncClient, session: AsyncSession, storage: SigningStorage
) -> None:
    source = await a_source(client, session, "paper.pdf", SourceType.PDF)

    response = await client.get(
        f"/sources/{source.id}/download", params={"inline": "true"}, headers=auth_header(STRANGER)
    )

    assert response.status_code == 404
    assert storage.signed == []
