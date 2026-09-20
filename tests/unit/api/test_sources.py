# /tests/unit/api/test_sources.py
"""Listing and reading sources: what a notebook's UI codes against.

Upload has its own failure modes and its own file; these are the read paths. Rows are
written straight to the session rather than through POST /sources, so no storage fake
is needed and the query under test is the only thing that can fail.
"""

import uuid

import pytest
from conftest import auth_header
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from models.source import Source, SourceStatus, SourceType

OWNER = "sources-owner@example.com"
STRANGER = "sources-stranger@example.com"


async def a_notebook(client: AsyncClient, email: str = OWNER) -> str:
    response = await client.post(
        "/notebooks", json={"name": "Sourced"}, headers=auth_header(email)
    )
    assert response.status_code == 201
    return response.json()["id"]


async def a_source(
    session: AsyncSession,
    notebook_id: str,
    *,
    filename: str = "note.txt",
    status: SourceStatus = SourceStatus.PROCESSED,
    chunk_count: int = 0,
    error_message: str | None = None,
) -> Source:
    source = Source(
        notebook_id=uuid.UUID(notebook_id),
        filename=filename,
        source_type=SourceType.TEXT,
        status=status,
        content_hash=uuid.uuid4().hex * 2,
        file_size_bytes=5,
        storage_key=f"{notebook_id}/{uuid.uuid4()}/{filename}",
        chunk_count=chunk_count,
        error_message=error_message,
    )
    session.add(source)
    await session.commit()
    return source


@pytest.mark.asyncio
async def test_list_reports_ingest_status_and_its_details(
    client: AsyncClient, session: AsyncSession
) -> None:
    """A failed source has to arrive with its reason, or the UI can only say "failed"."""
    notebook_id = await a_notebook(client)
    await a_source(
        session,
        notebook_id,
        status=SourceStatus.FAILED,
        error_message="pdf has no extractable text",
    )

    response = await client.get(
        f"/notebooks/{notebook_id}/sources", headers=auth_header(OWNER)
    )

    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["status"] == "failed"
    assert item["error_message"] == "pdf has no extractable text"
    assert item["chunk_count"] == 0


@pytest.mark.asyncio
async def test_list_pages_like_every_other_collection(
    client: AsyncClient, session: AsyncSession
) -> None:
    notebook_id = await a_notebook(client)
    for index in range(3):
        await a_source(session, notebook_id, filename=f"{index}.txt")

    first = await client.get(
        f"/notebooks/{notebook_id}/sources",
        params={"page": 1, "page_size": 2},
        headers=auth_header(OWNER),
    )

    body = first.json()
    assert body["total"] == 3
    assert len(body["items"]) == 2
    # The size asked for, not len(items): has_next divides by this.
    assert body["page_size"] == 2
    assert body["has_next"] is True

    second = await client.get(
        f"/notebooks/{notebook_id}/sources",
        params={"page": 2, "page_size": 2},
        headers=auth_header(OWNER),
    )
    assert len(second.json()["items"]) == 1
    assert second.json()["has_next"] is False
    ids = [item["id"] for item in body["items"] + second.json()["items"]]
    assert len(set(ids)) == 3


@pytest.mark.asyncio
async def test_an_empty_notebook_lists_a_well_formed_page(client: AsyncClient) -> None:
    """page_size 0 would be a page a client cannot page through, and a division by it."""
    notebook_id = await a_notebook(client)

    response = await client.get(
        f"/notebooks/{notebook_id}/sources", headers=auth_header(OWNER)
    )

    body = response.json()
    assert body["items"] == []
    assert body["total"] == 0
    assert body["page_size"] > 0
    assert body["has_next"] is False


@pytest.mark.asyncio
async def test_listing_another_users_notebook_is_a_404(
    client: AsyncClient, session: AsyncSession
) -> None:
    notebook_id = await a_notebook(client)
    await a_source(session, notebook_id)

    response = await client.get(
        f"/notebooks/{notebook_id}/sources", headers=auth_header(STRANGER)
    )

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_get_one_source_carries_the_same_fields_as_the_list(
    client: AsyncClient, session: AsyncSession
) -> None:
    notebook_id = await a_notebook(client)
    source = await a_source(session, notebook_id, chunk_count=7)

    response = await client.get(f"/sources/{source.id}", headers=auth_header(OWNER))

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == str(source.id)
    assert body["chunk_count"] == 7
    assert body["error_message"] is None


@pytest.mark.asyncio
async def test_get_another_users_source_is_a_404(
    client: AsyncClient, session: AsyncSession
) -> None:
    notebook_id = await a_notebook(client)
    source = await a_source(session, notebook_id)

    response = await client.get(f"/sources/{source.id}", headers=auth_header(STRANGER))

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "SOURCE_NOT_FOUND"
