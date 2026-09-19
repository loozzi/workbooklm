# /tests/integration/test_reingest_cleanup.py
"""Re-ingesting a source leaves exactly the new chunker's points in Qdrant.

Run `docker compose --env-file src/.env -f docker/docker-compose-dev.yaml up -d qdrant`
first. Without Qdrant the whole file skips instead of failing.

Point IDs are `uuid5(source_id:chunk_index)` (D4), so a re-ingest that yields fewer
chunks overwrites the first M and would silently keep the old N-M. The unit suite
pins that `ingest()` asks for the trim; only a real engine shows the filter —
`source_id` UUID index plus a `chunk_index` range — deletes exactly the leftovers and
nothing of a neighbouring source. The embedding service is a stub (no model), since
what is under test is point bookkeeping, not vectors.
"""

import socket
import uuid
from urllib.parse import urlparse

import pytest
from qdrant_client import models

from config import get_settings
from rag.ingestion.chunkers.recursive import RecursiveChunker
from rag.ingestion.chunkers.structural import StructuralChunker
from rag.ingestion.service import IngestionService
from rag.retrieval.vector_store import VectorStore
from rag.schemas import ChunkConfig, SourceMetadata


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


DIMENSION = 4
# Headed and long enough that the baseline at a small window produces many more
# chunks than structural at a large one — the M < N case the trim exists for.
DOCUMENT = "\n\n".join(
    f"# Section {s}\n\n" + " ".join(f"Sentence {s}.{i} is here." for i in range(30))
    for s in range(4)
).encode()


class StubEmbeddingService:
    async def abatch_embed(self, texts: list[str], dimension: int) -> list[list[float]]:
        return [[1.0] + [0.0] * (dimension - 1) for _ in texts]


@pytest.fixture
async def store():
    """A collection of its own per run, dropped afterwards, so dev data is left alone."""
    vector_store = VectorStore(url=settings.qdrant.url, api_key=settings.qdrant.api_key)
    notebook_id = uuid.uuid4()
    async with vector_store:
        try:
            yield vector_store, notebook_id
        finally:
            name = vector_store.collection_name(notebook_id)
            if await vector_store.client.collection_exists(name):
                await vector_store.client.delete_collection(name)


async def count(store: VectorStore, notebook_id: uuid.UUID, source_id: uuid.UUID) -> int:
    result = await store.client.count(
        collection_name=store.collection_name(notebook_id),
        count_filter=models.Filter(
            must=[
                models.FieldCondition(
                    key="source_id", match=models.MatchValue(value=str(source_id))
                )
            ]
        ),
        exact=True,
    )
    return result.count


async def test_reingesting_with_fewer_chunks_leaves_exactly_the_new_chunks(store, tmp_path):
    vector_store, notebook_id = store
    service = IngestionService(
        embedding_service=StubEmbeddingService(),  # type: ignore[arg-type]
        vector_store=vector_store,
        embedding_dimension=DIMENSION,
    )
    path = tmp_path / "doc.txt"
    path.write_bytes(DOCUMENT)
    source = SourceMetadata(source_id=uuid.uuid4(), source_type="text", filename="doc.txt")
    neighbour = SourceMetadata(source_id=uuid.uuid4(), source_type="text", filename="n.txt")

    await service.ingest(
        path,
        neighbour,
        ChunkConfig(chunk_size=64, chunk_overlap=8),
        notebook_id=notebook_id,
        chunker=RecursiveChunker("text"),
    )
    first = await service.ingest(
        path,
        source,
        ChunkConfig(chunk_size=64, chunk_overlap=8),
        notebook_id=notebook_id,
        chunker=RecursiveChunker("text"),
    )
    second = await service.ingest(
        path,
        source,
        ChunkConfig(chunk_size=512, chunk_overlap=64),
        notebook_id=notebook_id,
        chunker=StructuralChunker("text"),
    )

    assert len(second) < len(first)
    assert await count(vector_store, notebook_id, source.source_id) == len(second)
    # The trim is scoped to its own source: the neighbour keeps every point.
    assert await count(vector_store, notebook_id, neighbour.source_id) == len(first)


async def test_delete_source_from_zero_removes_the_whole_source(store, tmp_path):
    vector_store, notebook_id = store
    service = IngestionService(
        embedding_service=StubEmbeddingService(),  # type: ignore[arg-type]
        vector_store=vector_store,
        embedding_dimension=DIMENSION,
    )
    path = tmp_path / "doc.txt"
    path.write_bytes(DOCUMENT)
    source = SourceMetadata(source_id=uuid.uuid4(), source_type="text", filename="doc.txt")
    await service.ingest(path, source, ChunkConfig(), notebook_id=notebook_id)

    await vector_store.delete_source(notebook_id, source.source_id)

    assert await count(vector_store, notebook_id, source.source_id) == 0


async def test_delete_source_on_a_missing_collection_is_a_no_op(store):
    vector_store, notebook_id = store

    await vector_store.delete_source(notebook_id, uuid.uuid4())
