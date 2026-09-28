# /tests/integration/test_notebook_scoping.py
"""Notebook and source scoping against a real Qdrant: the proof that nothing leaks.

Run `docker compose --env-file src/.env -f docker/docker-compose-dev.yaml up -d qdrant`
first. Without Qdrant the whole file skips instead of failing.

The unit tests pin the filter `search` *builds*; only a real engine can show that the
filter *holds* — that a UUID payload index matches the string the payload was stamped
with, that a prefetch honours its own filter, and that top-k is counted after scoping
rather than before. Vectors are written by hand (no embedding model, no BM25 model) so
every ranking below is chosen, not incidental: the chunks that must be excluded are
always the ones that would rank first without the filter.
"""

import socket
import uuid
from urllib.parse import urlparse

import pytest
from qdrant_client.models import PointStruct
from qdrant_client.models import SparseVector as QdrantSparseVector

from config import get_settings
from rag.generation.verifier import cosine_similarity
from rag.retrieval.vector_store import VectorStore
from rag.schemas import Chunk, SparseVector


def _reachable(url: str | None) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    host = parsed.hostname or "localhost"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


settings = get_settings()

if not _reachable(settings.qdrant.url):
    pytest.skip("Qdrant is not reachable", allow_module_level=True)


DENSE_SIZE = 2
TERM = 1  # the one sparse index every chunk and the query share
QUERY_DENSE = [1.0, 0.0]
QUERY_SPARSE = SparseVector(indices=[TERM], values=[1.0])

# The three shapes `search` can take. Every scoping guarantee is asserted on all of
# them, because each builds its query differently and RRF has two prefetches to leak.
LEGS = {
    "dense": {"query_vector": QUERY_DENSE},
    "sparse": {"query_sparse_vector": QUERY_SPARSE},
    "rrf": {"query_vector": QUERY_DENSE, "query_sparse_vector": QUERY_SPARSE},
}

# Closer to the query on both legs: a higher cosine and a higher term frequency.
NEAR = ([1.0, 0.05], 5.0)
FAR = ([0.2, 1.0], 1.0)


def chunks(source_id: uuid.UUID, count: int) -> list[Chunk]:
    return [
        Chunk(
            source_id=source_id,
            source_type="text",
            chunk_index=index,
            text=f"chunk {index} of {source_id}",
            section_path=[],
        )
        for index in range(count)
    ]


async def write(
    store: VectorStore,
    notebook_id: uuid.UUID,
    items: list[Chunk],
    shape: tuple[list[float], float],
) -> None:
    dense, tf = shape
    await store.upsert_chunks(
        notebook_id=notebook_id,
        chunks=items,
        vectors=[dense] * len(items),
        sparse_vectors=[SparseVector(indices=[TERM], values=[tf])] * len(items),
    )


@pytest.fixture
async def store():
    """Collections of their own per run, dropped afterwards, so dev data is left alone."""
    vector_store = VectorStore(url=settings.qdrant.url, api_key=settings.qdrant.api_key)
    created: list[uuid.UUID] = []

    async def notebook() -> uuid.UUID:
        notebook_id = uuid.uuid4()
        await vector_store.ensure_collection(notebook_id, dense_size=DENSE_SIZE)
        created.append(notebook_id)
        return notebook_id

    async with vector_store:
        try:
            yield vector_store, notebook
        finally:
            for notebook_id in created:
                await vector_store.client.delete_collection(
                    vector_store.collection_name(notebook_id)
                )


def source_ids_of(results) -> set[uuid.UUID]:
    return {scored.chunk.source_id for scored in results}


@pytest.mark.parametrize("leg", LEGS)
async def test_a_notebook_never_returns_another_notebooks_chunks(store, leg):
    """Two notebooks, the other one's chunks always the better match."""
    vector_store, notebook = store
    mine, theirs = await notebook(), await notebook()
    my_source, their_source = uuid.uuid4(), uuid.uuid4()
    await write(vector_store, mine, chunks(my_source, 5), FAR)
    await write(vector_store, theirs, chunks(their_source, 5), NEAR)

    results = await vector_store.search(notebook_id=mine, limit=10, **LEGS[leg])

    assert source_ids_of(results) == {my_source}
    assert len(results) == 5


@pytest.mark.parametrize("leg", LEGS)
async def test_another_notebooks_source_id_selects_nothing(store, leg):
    """A source filter cannot be used to reach across: it narrows, it never widens."""
    vector_store, notebook = store
    mine, theirs = await notebook(), await notebook()
    await write(vector_store, mine, chunks(uuid.uuid4(), 5), FAR)
    their_source = uuid.uuid4()
    await write(vector_store, theirs, chunks(their_source, 5), NEAR)

    results = await vector_store.search(
        notebook_id=mine, limit=10, source_ids=[their_source], **LEGS[leg]
    )

    assert results == []


@pytest.mark.parametrize("leg", LEGS)
async def test_a_foreign_point_inside_the_collection_is_filtered_out(store, leg):
    """The filter, not only the collection name, is what keeps a notebook scoped.

    A point stamped with another notebook's id is written straight into this
    collection — the state a bug in collection naming or a bad backfill would leave
    behind — and made the best possible match. Only the `notebook_id` condition can
    keep it out, so this is the test that fails if that condition is ever dropped.
    """
    vector_store, notebook = store
    mine = await notebook()
    my_source = uuid.uuid4()
    await write(vector_store, mine, chunks(my_source, 3), FAR)

    intruder = chunks(uuid.uuid4(), 1)[0]
    dense, tf = NEAR
    await vector_store.client.upsert(
        collection_name=vector_store.collection_name(mine),
        points=[
            PointStruct(
                id=str(intruder.point_id),
                vector={
                    "dense": dense,
                    "sparse": QdrantSparseVector(indices=[TERM], values=[tf]),
                },
                payload=VectorStore._payload(uuid.uuid4(), intruder),
            )
        ],
    )

    results = await vector_store.search(notebook_id=mine, limit=10, **LEGS[leg])

    assert source_ids_of(results) == {my_source}


@pytest.mark.parametrize("leg", LEGS)
async def test_a_wrongly_resolved_collection_returns_nothing(store, leg, monkeypatch):
    """If `collection_name` ever pointed at the wrong notebook, the answer is empty.

    The failure D7 alone cannot survive: per-notebook collections isolate only as long
    as the name is derived correctly. With the name forced to another notebook's
    collection, the `notebook_id` filter turns what would be a leak into no results.
    """
    vector_store, notebook = store
    mine, theirs = await notebook(), await notebook()
    await write(vector_store, theirs, chunks(uuid.uuid4(), 5), NEAR)

    their_collection = vector_store.collection_name(theirs)
    monkeypatch.setattr(vector_store, "collection_name", lambda _: their_collection)

    results = await vector_store.search(notebook_id=mine, limit=10, **LEGS[leg])

    assert results == []


@pytest.mark.parametrize("leg", LEGS)
async def test_a_source_filter_still_fills_top_k(store, leg):
    """The reason the filter lives in Qdrant: post-filtering would return nothing here.

    Ten chunks from the selected source, ten better-matching ones from another source
    of the same notebook. The unfiltered top 5 is entirely the other source, so
    "search, then drop what is not selected" yields zero. Filtering in the engine
    yields five, all from the selection.
    """
    vector_store, notebook = store
    mine = await notebook()
    selected, other = uuid.uuid4(), uuid.uuid4()
    await write(vector_store, mine, chunks(selected, 10), FAR)
    await write(vector_store, mine, chunks(other, 10), NEAR)

    unfiltered = await vector_store.search(notebook_id=mine, limit=5, **LEGS[leg])
    # Guards the setup: if the other source did not win without a filter, this test
    # would pass for a post-filtering implementation too and prove nothing.
    assert source_ids_of(unfiltered) == {other}

    results = await vector_store.search(
        notebook_id=mine, limit=5, source_ids=[selected], **LEGS[leg]
    )

    assert len(results) == 5
    assert source_ids_of(results) == {selected}


async def test_several_source_ids_match_any_of_them(store):
    vector_store, notebook = store
    mine = await notebook()
    first, second, excluded = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await write(vector_store, mine, chunks(first, 3), FAR)
    await write(vector_store, mine, chunks(second, 3), FAR)
    await write(vector_store, mine, chunks(excluded, 3), NEAR)

    results = await vector_store.search(
        notebook_id=mine, query_vector=QUERY_DENSE, limit=10, source_ids=[first, second]
    )

    assert source_ids_of(results) == {first, second}
    assert len(results) == 6


# ── reading chunks back by id (the citation card) ─────────────────────────────


async def test_chunks_are_read_back_by_id_in_the_order_asked(store):
    vector_store, notebook = store
    mine = await notebook()
    items = chunks(uuid.uuid4(), 3)
    await write(vector_store, mine, items, FAR)

    found = await vector_store.get_chunks(mine, [items[2].point_id, items[0].point_id])

    assert [chunk.text for chunk in found] == [items[2].text, items[0].text]


async def test_another_notebooks_chunk_id_reads_nothing(store):
    """A point ID is not a capability: the notebook scope applies to reads by id too."""
    vector_store, notebook = store
    mine, theirs = await notebook(), await notebook()
    await write(vector_store, mine, chunks(uuid.uuid4(), 1), FAR)
    their_chunk = chunks(uuid.uuid4(), 1)[0]
    await write(vector_store, theirs, [their_chunk], FAR)

    assert await vector_store.get_chunks(mine, [their_chunk.point_id]) == []


async def test_a_foreign_point_inside_the_collection_is_not_read_by_id(store):
    vector_store, notebook = store
    mine = await notebook()
    intruder = chunks(uuid.uuid4(), 1)[0]
    dense, tf = NEAR
    await vector_store.client.upsert(
        collection_name=vector_store.collection_name(mine),
        points=[
            PointStruct(
                id=str(intruder.point_id),
                vector={
                    "dense": dense,
                    "sparse": QdrantSparseVector(indices=[TERM], values=[tf]),
                },
                payload=VectorStore._payload(uuid.uuid4(), intruder),
            )
        ],
    )

    assert await vector_store.get_chunks(mine, [intruder.point_id]) == []


async def test_unknown_ids_and_a_missing_collection_read_nothing(store):
    vector_store, notebook = store
    mine = await notebook()

    assert await vector_store.get_chunks(mine, [uuid.uuid4()]) == []
    assert await vector_store.get_chunks(uuid.uuid4(), [uuid.uuid4()]) == []


@pytest.mark.parametrize("leg", LEGS)
async def test_every_leg_returns_each_points_stored_dense_vector(store, leg):
    """What the citation verifier reads instead of re-embedding the chunk (D46).
    Qdrant normalises vectors for cosine, so the direction is what must survive."""
    vector_store, notebook = store
    mine = await notebook()
    await write(vector_store, mine, chunks(uuid.uuid4(), 3), FAR)

    results = await vector_store.search(notebook_id=mine, limit=10, **LEGS[leg])

    assert results
    dense, _ = FAR
    for scored in results:
        assert scored.dense_vector is not None
        assert cosine_similarity(scored.dense_vector, dense) == pytest.approx(1.0)
