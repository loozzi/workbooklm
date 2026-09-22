# /tests/unit/rag/test_vector_store_delete.py
"""Deletes against a fake Qdrant client: whole notebooks, and whole sources.

A notebook owns its collection outright (D7), so its delete is a drop rather than a
filtered point delete — that is the difference worth pinning here, plus the part a
cascade depends on: a notebook that never ingested anything has no collection, and
deleting it must succeed rather than raise.

A notebook has one collection per embedding (`embedding_fingerprint`), so a delete
must reach all of them — otherwise switching the provider back would resurrect
deleted data.
"""

import uuid
from types import SimpleNamespace

import pytest

from rag.retrieval.vector_store import VectorStore


class FakeQdrantClient:
    """Records collection drops instead of performing them."""

    def __init__(self, existing: set[str] | None = None) -> None:
        self.existing = existing or set()
        self.dropped: list[str] = []
        self.point_deletes: list[str] = []

    async def collection_exists(self, collection_name: str) -> bool:
        return collection_name in self.existing

    async def get_collections(self) -> SimpleNamespace:
        return SimpleNamespace(
            collections=[SimpleNamespace(name=name) for name in sorted(self.existing)]
        )

    async def delete(self, collection_name: str, **_kwargs: object) -> None:
        self.point_deletes.append(collection_name)

    async def delete_collection(self, collection_name: str) -> None:
        self.dropped.append(collection_name)
        self.existing.discard(collection_name)


NOTEBOOK_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
BASE = f"notebook_{str(NOTEBOOK_ID).replace('-', '_')}"


def make_store(
    existing: set[str], embedding_tag: str | None = None
) -> tuple[VectorStore, FakeQdrantClient]:
    store = VectorStore(url="http://localhost:6333", embedding_tag=embedding_tag)
    client = FakeQdrantClient(existing)
    # Pre-seeding `_client` is what makes connect() a no-op, so no network is touched.
    store._client = client
    return store, client


@pytest.mark.asyncio
async def test_delete_notebook_drops_the_collection() -> None:
    store, client = make_store({BASE})

    await store.delete_notebook(NOTEBOOK_ID)

    assert client.dropped == [store.collection_name(NOTEBOOK_ID)]


@pytest.mark.asyncio
async def test_delete_notebook_is_a_noop_when_nothing_was_ingested() -> None:
    """A notebook with no sources has no collection; the cascade must not fail on it."""
    store, client = make_store(set())

    await store.delete_notebook(NOTEBOOK_ID)

    assert client.dropped == []


@pytest.mark.asyncio
async def test_delete_notebook_drops_every_embeddings_collection() -> None:
    """Legacy, live and previous-embedding collections all go; a neighbour stays.

    `BASE + "9"` is the prefix trap: a notebook id that merely starts with this one's
    must not be swept up by a bare `startswith`.
    """
    neighbour = f"{BASE}9__new"
    store, client = make_store(
        {BASE, f"{BASE}__old", f"{BASE}__new", neighbour}, embedding_tag="new"
    )

    await store.delete_notebook(NOTEBOOK_ID)

    assert sorted(client.dropped) == sorted([BASE, f"{BASE}__old", f"{BASE}__new"])
    assert client.existing == {neighbour}


def test_collection_name_carries_the_embedding_tag() -> None:
    assert VectorStore(url="http://x").collection_name(NOTEBOOK_ID) == BASE
    tagged = VectorStore(url="http://x", embedding_tag="bge").collection_name(NOTEBOOK_ID)
    assert tagged == f"{BASE}__bge"


@pytest.mark.asyncio
async def test_whole_source_delete_reaches_every_embeddings_collection() -> None:
    """Or switching back to the old provider would bring a deleted source back."""
    store, client = make_store({f"{BASE}__old", f"{BASE}__new"}, embedding_tag="new")

    await store.delete_source(NOTEBOOK_ID, uuid.uuid4())

    assert sorted(client.point_deletes) == [f"{BASE}__new", f"{BASE}__old"]


@pytest.mark.asyncio
async def test_reingest_trim_touches_only_the_live_collection() -> None:
    store, client = make_store({f"{BASE}__old", f"{BASE}__new"}, embedding_tag="new")

    await store.delete_source(NOTEBOOK_ID, uuid.uuid4(), from_index=3)

    assert client.point_deletes == [f"{BASE}__new"]
