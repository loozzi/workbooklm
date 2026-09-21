# /tests/integration/test_sparse_ingest.py
"""The sparse write path against a real BM25 model and a real Qdrant.

Run `docker compose --env-file src/.env -f docker/docker-compose-dev.yaml up -d qdrant`
first. Without Qdrant — or without the fastembed model, which downloads on first use —
the whole file skips instead of failing: an integration test that goes red for missing
infrastructure tells you nothing.

Guide 02 §8 is the reason this file exists at all. Three of the four worst failures in
this feature raise no exception — a query encoded as a document, a collection missing
`Modifier.IDF`, an upsert that quietly drops the dense vector — so the only proof that
the slot is actually filled is a round trip that reads a point back.
"""

import socket
import uuid
from urllib.parse import urlparse

import pytest

from config import get_settings
from rag.retrieval.vector_store import VectorStore
from rag.schemas import Chunk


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

try:
    from rag.retrieval.sparse_encoder import SparseEncoder

    encoder = SparseEncoder()
except Exception as exc:  # pragma: no cover - depends on the model cache being warm
    pytest.skip(f"fastembed BM25 model unavailable: {exc}", allow_module_level=True)


DENSE_SIZE = 4
DOCUMENTS = [
    "The retrieval pipeline fuses dense and sparse candidates with reciprocal rank fusion.",
    "Ingestion loads a PDF, chunks it, and writes the chunks to Qdrant.",
]


@pytest.fixture
async def store():
    """A collection of its own per run, dropped afterwards, so dev data is left alone."""
    vector_store = VectorStore(url=settings.qdrant.url, api_key=settings.qdrant.api_key)
    notebook_id = uuid.uuid4()
    async with vector_store:
        await vector_store.ensure_collection(notebook_id, dense_size=DENSE_SIZE)
        try:
            yield vector_store, notebook_id
        finally:
            await vector_store.client.delete_collection(
                vector_store.collection_name(notebook_id)
            )


def chunks(source_id: uuid.UUID) -> list[Chunk]:
    return [
        Chunk(
            source_id=source_id,
            source_type="text",
            chunk_index=index,
            text=text,
            section_path=[],
        )
        for index, text in enumerate(DOCUMENTS)
    ]


async def test_ensure_collection_declares_the_idf_modifier(store):
    """Without `Modifier.IDF` the scores silently become raw term frequency.

    Read back from the server rather than asserted against the constant in the source,
    because the failure this guards against is a collection whose config differs from
    the code's: `ensure_collection` only creates, never edits, so a collection made
    before the modifier was added keeps the old config and nothing says so.
    """
    from qdrant_client.models import Modifier

    vector_store, notebook_id = store
    info = await vector_store.client.get_collection(vector_store.collection_name(notebook_id))
    sparse_config = info.config.params.sparse_vectors["sparse"]

    assert sparse_config.modifier is Modifier.IDF


async def test_a_document_vector_carries_term_frequency_and_a_query_vector_does_not():
    """The single easiest thing to get wrong: encoding a query as if it were a document.

    Under `Modifier.IDF` a query vector only marks which terms are present — its
    weighting is the IDF Qdrant multiplies in. Weights that are not all equal mean
    `embed()` was used where `query_embed()` belongs, which skews every score without
    raising anything.
    """
    document = encoder.encode_documents(["cache cache cache miss"])[0]
    query = encoder.encode_query("cache miss")

    assert len(document.indices) == len(document.values)
    # "cache" occurs three times, "miss" once, so their weights must differ.
    assert len(set(document.values)) > 1
    assert set(query.values) == {1.0}


async def test_upserted_points_carry_both_vectors_and_are_findable_by_sparse_search(store):
    vector_store, notebook_id = store
    source_id = uuid.uuid4()
    items = chunks(source_id)

    await vector_store.upsert_chunks(
        notebook_id=notebook_id,
        chunks=items,
        vectors=[[0.1, 0.2, 0.3, 0.4]] * len(items),
        sparse_vectors=encoder.encode_documents(DOCUMENTS),
    )

    collection = vector_store.collection_name(notebook_id)
    stored = await vector_store.client.retrieve(
        collection_name=collection,
        ids=[str(item.point_id) for item in items],
        with_vectors=True,
    )
    # Both slots on the same point. Writing sparse in a second upsert would have left
    # "dense" empty here, and the symptom would have surfaced in hybrid_search.py.
    for point in stored:
        assert set(point.vector) == {"dense", "sparse"}
        # Length, not the values: a COSINE collection stores the normalized vector.
        assert len(point.vector["dense"]) == DENSE_SIZE
        assert point.vector["sparse"].indices

    from qdrant_client.models import SparseVector as QdrantSparseVector

    query = encoder.encode_query("reciprocal rank fusion")
    results = await vector_store.client.query_points(
        collection_name=collection,
        query=QdrantSparseVector(indices=query.indices, values=query.values),
        using="sparse",
        limit=5,
    )

    assert results.points, "sparse search returned nothing — the slot was not filled"
    assert results.points[0].id == str(items[0].point_id)


async def test_a_chunk_with_no_indexable_terms_is_still_stored_dense_only(store):
    """All-stopword text encodes to nothing; the point must survive without a sparse slot."""
    vector_store, notebook_id = store
    source_id = uuid.uuid4()
    item = Chunk(
        source_id=source_id,
        source_type="text",
        chunk_index=0,
        text="the of and a",
        section_path=[],
    )
    sparse = encoder.encode_documents([item.text])
    assert sparse[0].is_empty, "the premise of this test no longer holds"

    await vector_store.upsert_chunks(
        notebook_id=notebook_id,
        chunks=[item],
        vectors=[[0.1, 0.2, 0.3, 0.4]],
        sparse_vectors=sparse,
    )

    (stored,) = await vector_store.client.retrieve(
        collection_name=vector_store.collection_name(notebook_id),
        ids=[str(item.point_id)],
        with_vectors=True,
    )
    assert set(stored.vector) == {"dense"}
