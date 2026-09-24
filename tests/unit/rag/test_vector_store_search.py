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


# ---------------------------------------------------------------------------
# Scoping: every leg is filtered inside Qdrant, never afterwards in Python
# ---------------------------------------------------------------------------


def conditions(query_filter) -> dict[str, object]:
    """A filter's `must` conditions as {field: match}, so a test reads the scope directly."""
    return {condition.key: condition.match for condition in query_filter.must}


def all_filters(query: dict) -> list:
    """Every filter one query_points call carries: the outer one plus each prefetch's."""
    return [query["query_filter"]] + [
        prefetch.filter for prefetch in query.get("prefetch", [])
    ]


LEGS = {
    "dense": {"query_vector": [0.1, 0.2]},
    "sparse": {"query_sparse_vector": SparseVector(indices=[7], values=[1.0])},
    "rrf": {
        "query_vector": [0.1, 0.2],
        "query_sparse_vector": SparseVector(indices=[7], values=[1.0]),
    },
}


@pytest.mark.parametrize("leg", LEGS)
async def test_every_leg_is_filtered_to_the_notebook(store, leg):
    notebook_id = uuid.uuid4()

    await store.search(notebook_id=notebook_id, limit=5, **LEGS[leg])

    (query,) = store.client.queries
    filters = all_filters(query)
    # dense/sparse carry one filter; RRF carries three (outer + two prefetches).
    assert len(filters) == (3 if leg == "rrf" else 1)
    for query_filter in filters:
        assert conditions(query_filter)["notebook_id"].value == str(notebook_id)
        assert "source_id" not in conditions(query_filter)


@pytest.mark.parametrize("leg", LEGS)
async def test_source_ids_reach_every_leg_as_an_engine_filter(store, leg):
    """A prefetch left unfiltered would spend its candidates on other sources."""
    source_ids = [uuid.uuid4(), uuid.uuid4()]

    await store.search(notebook_id=uuid.uuid4(), limit=5, source_ids=source_ids, **LEGS[leg])

    (query,) = store.client.queries
    for query_filter in all_filters(query):
        assert conditions(query_filter)["source_id"].any == [str(s) for s in source_ids]


async def test_the_limit_reaches_qdrant_unchanged_when_filtering_by_source(store):
    """Filtering in the engine means `limit` is not inflated to survive a Python filter."""
    await store.search(
        notebook_id=uuid.uuid4(), query_vector=[0.1, 0.2], limit=5, source_ids=[uuid.uuid4()]
    )

    (query,) = store.client.queries
    assert query["limit"] == 5


async def test_results_are_returned_as_qdrant_ranked_them_without_a_python_filter():
    """Points Qdrant returns are passed through untouched — no second filter in Python.

    The fake ignores the filter on purpose and returns a point from a source outside the
    selection. If `search` post-filtered, this point would vanish; it must not, because
    the only place scoping may happen is the query Qdrant receives.
    """
    vector_store = VectorStore(url="http://localhost:6333")
    vector_store._client = FakeQdrantClient([FakePoint(payload(0), score=1.0)])

    results = await vector_store.search(
        notebook_id=uuid.uuid4(), query_vector=[0.1, 0.2], limit=5, source_ids=[uuid.uuid4()]
    )

    assert len(results) == 1


async def test_an_empty_source_selection_returns_nothing_without_querying(store):
    """Empty means "no source selected", not "no restriction" — the widest search."""
    results = await store.search(
        notebook_id=uuid.uuid4(), query_vector=[0.1, 0.2], limit=5, source_ids=[]
    )

    assert results == []
    assert store.client.queries == []


class VectorPoint(FakePoint):
    """A point returned with its named vectors, as `with_vectors=["dense"]` gives it."""

    def __init__(self, payload: dict, score: float, vector: dict) -> None:
        super().__init__(payload, score)
        self.vector = vector


@pytest.mark.parametrize(
    "query",
    [
        {"query_vector": [0.1, 0.2]},
        {"query_sparse_vector": SparseVector(indices=[7], values=[1.0])},
        {
            "query_vector": [0.1, 0.2],
            "query_sparse_vector": SparseVector(indices=[7], values=[1.0]),
        },
    ],
)
async def test_every_search_returns_the_stored_dense_vector(query):
    """The citation verifier compares claims against it instead of re-embedding the
    chunk (D46) — whichever leg found the point, it was written with one."""
    store = VectorStore(url="http://localhost:6333")
    store._client = FakeQdrantClient(
        [VectorPoint(payload(0), score=1.0, vector={"dense": [0.6, 0.8]})]
    )

    results = await store.search(notebook_id=uuid.uuid4(), limit=5, **query)

    (sent,) = store.client.queries
    assert sent["with_vectors"] == ["dense"]
    assert results[0].dense_vector == [0.6, 0.8]
    # Never in a dump: an eval result file would carry a thousand floats per chunk.
    assert "dense_vector" not in results[0].model_dump()


async def test_a_point_without_vectors_leaves_the_field_empty(store):
    results = await store.search(notebook_id=uuid.uuid4(), query_vector=[0.1, 0.2], limit=5)

    assert results[0].dense_vector is None
