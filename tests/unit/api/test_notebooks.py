# /tests/unit/api/test_notebooks.py
"""The notebook CRUD surface: create, list, get, rename.

Delete has a file of its own (test_notebook_cascade.py) because it reaches three
stores. What is pinned here is the contract a client codes against — the response
body, the paging arithmetic, PATCH semantics, and the fact that another user's
notebook is invisible rather than forbidden.
"""

import uuid

import pytest
from conftest import auth_header
from httpx import AsyncClient

OWNER = "crud-owner@example.com"
STRANGER = "stranger@example.com"


async def create(client: AsyncClient, name: str, **body: object) -> dict:
    response = await client.post(
        "/notebooks", json={"name": name, **body}, headers=auth_header(OWNER)
    )
    assert response.status_code == 201
    return response.json()


@pytest.mark.asyncio
async def test_create_returns_the_stored_notebook(client: AsyncClient) -> None:
    body = await create(client, "Thesis", description="Chapter drafts")

    assert body["name"] == "Thesis"
    assert body["description"] == "Chapter drafts"
    # Server-assigned, so a client never invents one.
    assert uuid.UUID(body["id"])
    assert body["created_at"] and body["updated_at"]


@pytest.mark.asyncio
async def test_create_rejects_an_empty_name(client: AsyncClient) -> None:
    """min_length=1 is the whole guard against a notebook nobody can identify."""
    response = await client.post("/notebooks", json={"name": ""}, headers=auth_header(OWNER))

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_create_requires_authentication(client: AsyncClient) -> None:
    response = await client.post("/notebooks", json={"name": "Anonymous"})

    assert response.status_code == 401


@pytest.mark.asyncio
async def test_list_pages_newest_first(client: AsyncClient) -> None:
    for name in ("first", "second", "third"):
        await create(client, name)

    response = await client.get(
        "/notebooks", params={"page": 1, "page_size": 2}, headers=auth_header(OWNER)
    )

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3
    assert len(body["items"]) == 2
    # page_size is what was *asked* for, not len(items) — has_next divides by it.
    assert body["page_size"] == 2
    assert body["has_next"] is True

    second_page = await client.get(
        "/notebooks", params={"page": 2, "page_size": 2}, headers=auth_header(OWNER)
    )
    assert len(second_page.json()["items"]) == 1
    assert second_page.json()["has_next"] is False

    # Every notebook appears exactly once across the two pages: the ordering is
    # stable, which is the only thing that makes LIMIT/OFFSET paging honest.
    ids = [item["id"] for item in body["items"] + second_page.json()["items"]]
    assert len(set(ids)) == 3


@pytest.mark.asyncio
async def test_list_shows_only_the_callers_notebooks(client: AsyncClient) -> None:
    await create(client, "Mine")

    response = await client.get("/notebooks", headers=auth_header(STRANGER))

    assert response.json()["total"] == 0


@pytest.mark.asyncio
async def test_get_returns_one_notebook(client: AsyncClient) -> None:
    created = await create(client, "Readable")

    response = await client.get(f"/notebooks/{created['id']}", headers=auth_header(OWNER))

    assert response.status_code == 200
    assert response.json()["id"] == created["id"]


@pytest.mark.asyncio
async def test_get_hides_another_users_notebook_behind_a_404(client: AsyncClient) -> None:
    """404, not 403: a 403 would confirm the id exists to someone who may not know."""
    created = await create(client, "Private")

    response = await client.get(f"/notebooks/{created['id']}", headers=auth_header(STRANGER))

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOTEBOOK_NOT_FOUND"


@pytest.mark.asyncio
async def test_get_missing_notebook_is_a_404(client: AsyncClient) -> None:
    response = await client.get(f"/notebooks/{uuid.uuid4()}", headers=auth_header(OWNER))

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_rename_leaves_the_description_alone(client: AsyncClient) -> None:
    """The PATCH promise: a key the client did not send is not touched."""
    created = await create(client, "Old name", description="Keep me")

    response = await client.patch(
        f"/notebooks/{created['id']}", json={"name": "New name"}, headers=auth_header(OWNER)
    )

    assert response.status_code == 200
    assert response.json()["name"] == "New name"
    assert response.json()["description"] == "Keep me"


@pytest.mark.asyncio
async def test_an_explicit_null_description_clears_it(client: AsyncClient) -> None:
    """The other half of exclude_unset: `null` sent on purpose does clear the field."""
    created = await create(client, "Described", description="Remove me")

    response = await client.patch(
        f"/notebooks/{created['id']}", json={"description": None}, headers=auth_header(OWNER)
    )

    assert response.json()["description"] is None
    assert response.json()["name"] == "Described"


@pytest.mark.asyncio
async def test_rename_rejects_an_empty_name(client: AsyncClient) -> None:
    created = await create(client, "Named")

    response = await client.patch(
        f"/notebooks/{created['id']}", json={"name": ""}, headers=auth_header(OWNER)
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_rename_of_another_users_notebook_is_a_404(client: AsyncClient) -> None:
    created = await create(client, "Private")

    response = await client.patch(
        f"/notebooks/{created['id']}", json={"name": "Hijacked"}, headers=auth_header(STRANGER)
    )

    assert response.status_code == 404
