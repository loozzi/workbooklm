# /tests/unit/rag/test_vector_store_upsert.py
"""What `upsert_chunks` puts in a point, against a fake Qdrant client.

No Qdrant here on purpose: the thing worth pinning is the shape of the point — both
named vectors in one write — and that is decided before any bytes leave the process.
"""

import uuid
from types import SimpleNamespace

import pytest
from qdrant_client.models import PayloadSchemaType

from rag.retrieval.vector_store import VectorStore
from rag.schemas import Chunk, SparseVector


class FakeQdrantClient:
    """Records upserts and collection setup instead of performing them."""

    def __init__(self, existing: set[str] | None = None, dense_size: int = 2) -> None:
        self.upserts: list[tuple[str, list]] = []
        self.existing = existing or set()
        self.dense_size = dense_size
        self.created: list[str] = []
        self.indexes: list[tuple[str, str, object]] = []

    async def upsert(self, collection_name: str, points: list) -> None:
        self.upserts.append((collection_name, points))

    async def collection_exists(self, collection_name: str) -> bool:
        return collection_name in self.existing

    async def create_collection(self, collection_name: str, **_: object) -> None:
        self.created.append(collection_name)

    async def get_collection(self, collection_name: str) -> SimpleNamespace:
        dense = SimpleNamespace(size=self.dense_size)
        return SimpleNamespace(
            config=SimpleNamespace(params=SimpleNamespace(vectors={"dense": dense}))
        )

    async def create_payload_index(
        self, collection_name: str, field_name: str, field_schema: object
    ) -> None:
        self.indexes.append((collection_name, field_name, field_schema))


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


async def test_upsert_stamps_the_notebook_id_on_every_point(store):
    """The stamp is what every search filters on; a point without it is unreachable."""
    notebook_id = uuid.uuid4()

    await store.upsert_chunks(
        notebook_id=notebook_id,
        chunks=chunks(uuid.uuid4(), 2),
        vectors=[[1.0, 0.0], [0.0, 1.0]],
    )

    _, points = store.client.upserts[0]
    assert [point.payload["notebook_id"] for point in points] == [str(notebook_id)] * 2


async def test_notebook_id_stays_out_of_the_point_id_and_the_chunk(store):
    """D4: the ID is source_id + chunk_index only, so a re-ingest overwrites in place."""
    item = chunks(uuid.uuid4(), 1)[0]

    await store.upsert_chunks(notebook_id=uuid.uuid4(), chunks=[item], vectors=[[1.0, 0.0]])

    _, points = store.client.upserts[0]
    assert points[0].id == str(item.point_id)
    # The stamped payload still reads back as the same chunk (see `_to_scored_chunks`).
    assert Chunk.model_validate(points[0].payload) == item


async def test_ensure_collection_indexes_the_filtered_fields_on_a_new_collection(store):
    notebook_id = uuid.uuid4()
    name = store.collection_name(notebook_id)

    await store.ensure_collection(notebook_id, dense_size=2)

    assert store.client.created == [name]
    assert store.client.indexes == [
        (name, "notebook_id", PayloadSchemaType.UUID),
        (name, "source_id", PayloadSchemaType.UUID),
    ]


async def test_ensure_collection_indexes_a_collection_that_predates_the_indexes():
    """An existing collection is not recreated, but it still gets its indexes."""
    notebook_id = uuid.uuid4()
    vector_store = VectorStore(url="http://localhost:6333")
    name = vector_store.collection_name(notebook_id)
    vector_store._client = FakeQdrantClient(existing={name})

    await vector_store.ensure_collection(notebook_id, dense_size=2)

    assert vector_store.client.created == []
    assert {field for _, field, _ in vector_store.client.indexes} == {"notebook_id", "source_id"}


async def test_ensure_collection_refuses_a_collection_of_another_width():
    """An untagged legacy collection built for 1536-d must not take 1024-d vectors."""
    notebook_id = uuid.uuid4()
    vector_store = VectorStore(url="http://localhost:6333")
    name = vector_store.collection_name(notebook_id)
    vector_store._client = FakeQdrantClient(existing={name}, dense_size=1536)

    with pytest.raises(ValueError, match="1536-d"):
        await vector_store.ensure_collection(notebook_id, dense_size=1024)


def test_sparse_vector_rejects_unparallel_indices_and_values():
    with pytest.raises(ValueError, match="parallel"):
        SparseVector(indices=[1, 2], values=[1.0])
