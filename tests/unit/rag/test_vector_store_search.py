# /tests/unit/rag/test_vector_store_search.py
"""Which Qdrant query `search` builds, against a fake client.

No Qdrant here on purpose, for the same reason as `test_vector_store_upsert.py`: the
things worth pinning — which slot is queried, that the score survives, and that a
single-leg query is even possible — are all decided before any bytes leave the
process. `tests/integration/test_sparse_ingest.py` covers the round trip.
"""

import uuid

import pytest

from rag.retrieval.vector_store import VectorStore
from rag.schemas import Chunk, SparseVector


class FakePoint:
    def __init__(self, payload: dict, score: float) -> None:
        self.payload = payload
        self.score = score


class FakeResponse:
    def __init__(self, points: list[FakePoint]) -> None:
        self.points = points


class FakeQdrantClient:
    """Records queries instead of performing them."""

    def __init__(self, points: list[FakePoint] | None = None) -> None:
        self.queries: list[dict] = []
        self._points = points or []

    async def query_points(self, **kwargs) -> FakeResponse:
        self.queries.append(kwargs)
        return FakeResponse(self._points)


def payload(index: int) -> dict:
    return Chunk(
        source_id=uuid.uuid4(),
        source_type="text",
        chunk_index=index,
        text=f"chunk {index}",
        section_path=[],
    ).model_dump(mode="json")


@pytest.fixture
def store() -> VectorStore:
    vector_store = VectorStore(url="http://localhost:6333")
    # Pre-seeding `_client` is what makes connect() a no-op, so no network is touched.
    vector_store._client = FakeQdrantClient([FakePoint(payload(0), score=1.5)])
    return vector_store


async def test_sparse_only_queries_the_sparse_slot(store):
    """The config this whole feature is measured on: no dense vector at all."""
    results = await store.search(
        notebook_id=uuid.uuid4(),
        query_sparse_vector=SparseVector(indices=[7, 9], values=[1.0, 1.0]),
        limit=5,
    )

    (query,) = store.client.queries
    # Naming the slot is not optional — without `using` Qdrant answers from the wrong one.
    assert query["using"] == "sparse"
    assert "prefetch" not in query
    assert results[0].source == "sparse"
    # The score is what a reranker and any cross-query merge sort on; dropping it
    # leaves `ScoredChunk` carrying a constant.
    assert results[0].score == 1.5


async def test_dense_only_queries_the_dense_slot(store):
    results = await store.search(
        notebook_id=uuid.uuid4(),
        query_vector=[0.1, 0.2],
        limit=5,
    )

    (query,) = store.client.queries
    assert query["using"] == "dense"
    assert results[0].source == "dense"


async def test_both_vectors_fuse_server_side_over_deeper_prefetches(store):
    results = await store.search(
        notebook_id=uuid.uuid4(),
        query_vector=[0.1, 0.2],
        query_sparse_vector=SparseVector(indices=[7], values=[1.0]),
        limit=5,
    )

    (query,) = store.client.queries
    assert [prefetch.using for prefetch in query["prefetch"]] == ["dense", "sparse"]
    # Each leg reaches deeper than the fused limit, or RRF only ever re-ranks the
    # points both legs already agreed on.
    assert all(prefetch.limit > 5 for prefetch in query["prefetch"])
    assert results[0].source == "rrf"


async def test_an_unencodable_sparse_only_query_returns_nothing_without_querying(store):
    """An all-stopword query encodes to nothing. That is a real query, not a bug."""
    results = await store.search(
        notebook_id=uuid.uuid4(),
        query_sparse_vector=SparseVector(indices=[], values=[]),
        limit=5,
    )

    assert results == []
    assert store.client.queries == []


async def test_an_empty_sparse_vector_falls_back_to_dense_rather_than_fusing(store):
    await store.search(
        notebook_id=uuid.uuid4(),
        query_vector=[0.1, 0.2],
        query_sparse_vector=SparseVector(indices=[], values=[]),
        limit=5,
    )

    (query,) = store.client.queries
    assert query["using"] == "dense"


async def test_no_vector_at_all_is_a_caller_bug(store):
    """Returning [] here would read downstream as "the collection is empty"."""
    with pytest.raises(ValueError, match="dense vector"):
        await store.search(notebook_id=uuid.uuid4(), limit=5)
