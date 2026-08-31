# /tests/unit/rag/test_vector_store_upsert.py
"""What `upsert_chunks` puts in a point, against a fake Qdrant client.

No Qdrant here on purpose: the thing worth pinning is the shape of the point — both
named vectors in one write — and that is decided before any bytes leave the process.
"""

import uuid

import pytest

from rag.retrieval.vector_store import VectorStore
from rag.schemas import Chunk, SparseVector


class FakeQdrantClient:
    """Records upserts instead of performing them."""

    def __init__(self) -> None:
        self.upserts: list[tuple[str, list]] = []

    async def upsert(self, collection_name: str, points: list) -> None:
        self.upserts.append((collection_name, points))


@pytest.fixture
def store() -> VectorStore:
    vector_store = VectorStore(url="http://localhost:6333")
    # Pre-seeding `_client` is what makes connect() a no-op, so no network is touched.
    vector_store._client = FakeQdrantClient()
    return vector_store


def chunks(source_id: uuid.UUID, count: int) -> list[Chunk]:
    return [
        Chunk(
            source_id=source_id,
            source_type="text",
            chunk_index=index,
            text=f"chunk {index}",
            section_path=[],
        )
        for index in range(count)
    ]


async def test_upsert_writes_both_named_vectors_in_one_point(store):
    source_id = uuid.uuid4()
    items = chunks(source_id, 2)

    await store.upsert_chunks(
        notebook_id=uuid.uuid4(),
        chunks=items,
        vectors=[[1.0, 0.0], [0.0, 1.0]],
        sparse_vectors=[
            SparseVector(indices=[7, 9], values=[1.5, 0.5]),
            SparseVector(indices=[3], values=[2.0]),
        ],
    )

    _, points = store.client.upserts[0]
    # Both in the same point: a second upsert carrying only "sparse" would replace the
    # point whole and drop the dense vector.
    assert set(points[0].vector) == {"dense", "sparse"}
    assert points[0].vector["dense"] == [1.0, 0.0]
    assert points[0].vector["sparse"].indices == [7, 9]
    assert points[0].vector["sparse"].values == [1.5, 0.5]
    assert points[1].vector["sparse"].indices == [3]


async def test_upsert_without_sparse_vectors_writes_dense_only(store):
    """dense_enabled + sparse_enabled=False is a real config, not a missing argument."""
    await store.upsert_chunks(
        notebook_id=uuid.uuid4(),
        chunks=chunks(uuid.uuid4(), 1),
        vectors=[[1.0, 0.0]],
    )

    _, points = store.client.upserts[0]
    assert set(points[0].vector) == {"dense"}


async def test_upsert_omits_the_sparse_slot_for_a_chunk_with_no_indexable_terms(store):
    """A stopword-only chunk still gets stored — just with nothing in the sparse slot."""
    await store.upsert_chunks(
        notebook_id=uuid.uuid4(),
        chunks=chunks(uuid.uuid4(), 2),
        vectors=[[1.0, 0.0], [0.0, 1.0]],
        sparse_vectors=[
            SparseVector(indices=[], values=[]),
            SparseVector(indices=[3], values=[2.0]),
        ],
    )

    _, points = store.client.upserts[0]
    assert set(points[0].vector) == {"dense"}
    assert set(points[1].vector) == {"dense", "sparse"}


async def test_upsert_refuses_a_sparse_list_that_does_not_line_up_with_the_chunks(store):
    """Mispaired vectors must fail loudly, not store a chunk beside another's vector."""
    with pytest.raises(ValueError):
        await store.upsert_chunks(
            notebook_id=uuid.uuid4(),
            chunks=chunks(uuid.uuid4(), 2),
            vectors=[[1.0, 0.0], [0.0, 1.0]],
            sparse_vectors=[SparseVector(indices=[3], values=[2.0])],
        )


def test_sparse_vector_rejects_unparallel_indices_and_values():
    with pytest.raises(ValueError, match="parallel"):
        SparseVector(indices=[1, 2], values=[1.0])
