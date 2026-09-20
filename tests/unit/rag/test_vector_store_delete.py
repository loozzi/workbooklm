# /tests/unit/rag/test_vector_store_delete.py
"""`delete_notebook` drops the whole collection, against a fake Qdrant client.

A notebook owns its collection outright (D7), so its delete is a drop rather than a
filtered point delete — that is the difference worth pinning here, plus the part a
cascade depends on: a notebook that never ingested anything has no collection, and
deleting it must succeed rather than raise.
"""

import uuid

import pytest

from rag.retrieval.vector_store import VectorStore


class FakeQdrantClient:
    """Records collection drops instead of performing them."""

    def __init__(self, existing: set[str] | None = None) -> None:
        self.existing = existing or set()
        self.dropped: list[str] = []

    async def collection_exists(self, collection_name: str) -> bool:
        return collection_name in self.existing

    async def delete_collection(self, collection_name: str) -> None:
        self.dropped.append(collection_name)
        self.existing.discard(collection_name)


NOTEBOOK_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")


def make_store(existing: set[str]) -> tuple[VectorStore, FakeQdrantClient]:
    store = VectorStore(url="http://localhost:6333")
    client = FakeQdrantClient(existing)
    # Pre-seeding `_client` is what makes connect() a no-op, so no network is touched.
    store._client = client
    return store, client


@pytest.mark.asyncio
async def test_delete_notebook_drops_the_collection() -> None:
    store, client = make_store({f"notebook_{str(NOTEBOOK_ID).replace('-', '_')}"})

    await store.delete_notebook(NOTEBOOK_ID)

    assert client.dropped == [store.collection_name(NOTEBOOK_ID)]


@pytest.mark.asyncio
async def test_delete_notebook_is_a_noop_when_nothing_was_ingested() -> None:
    """A notebook with no sources has no collection; the cascade must not fail on it."""
    store, client = make_store(set())

    await store.delete_notebook(NOTEBOOK_ID)

    assert client.dropped == []
