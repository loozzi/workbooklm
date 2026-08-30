# /tests/unit/rag/test_ingestion_service.py
"""IngestionService wires validate_chunk between chunk() and embedding.

No chunker or embedding implementation exists yet (chunk-metadata-contract.md), so
`chunker` is injected as a stub here — these tests prove the pipeline order (load ->
chunk -> validate) and the fail-fast behaviour, not a working chunker.
"""

import uuid
from pathlib import Path

import pytest

from rag.ingestion.service import IngestionService
from rag.schemas import Chunk, ChunkConfig, ChunkerError, SourceMetadata

PAGE = b"""<html><head><title>The Page</title></head><body><article>
<h1>Intro</h1>
<p>Hello world, this is a reasonably long paragraph of body text used to keep the
extractor from discarding the article as boilerplate.</p>
</article></body></html>"""


class StubChunker:
    """A ChunkerProtocol double: hands back whatever chunks the test wants checked."""

    def __init__(self, chunks: list[Chunk]) -> None:
        self._chunks = chunks

    def chunk(self, document, config) -> list[Chunk]:
        return self._chunks


DIMENSION = 4


class StubEmbeddingService:
    """An EmbeddingService double: returns a fixed-size vector per text."""

    async def abatch_embed(self, texts: list[str], dimension: int) -> list[list[float]]:
        return [[0.0] * dimension for _ in texts]


class StubVectorStore:
    """A VectorStore double: records calls instead of talking to Qdrant."""

    def __init__(self) -> None:
        self.ensured: list[tuple] = []
        self.upserted: list[tuple] = []

    async def ensure_collection(self, notebook_id, dense_size: int) -> None:
        self.ensured.append((notebook_id, dense_size))

    async def upsert_chunks(self, notebook_id, chunks, vectors) -> None:
        self.upserted.append((notebook_id, chunks, vectors))


def text_metadata(source_id: uuid.UUID) -> SourceMetadata:
    return SourceMetadata(source_id=source_id, source_type="text", filename="notes.txt")


def web_metadata(source_id: uuid.UUID, url: str) -> SourceMetadata:
    return SourceMetadata(source_id=source_id, source_type="web", filename=url, url=url)


def write(tmp_path: Path, name: str, content: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(content)
    return path


def service() -> IngestionService:
    return IngestionService(
        embedding_service=StubEmbeddingService(),
        vector_store=StubVectorStore(),
        embedding_dimension=DIMENSION,
    )


async def test_ingest_returns_every_chunk_the_chunker_produces_once_validated(tmp_path):
    source_id = uuid.uuid4()
    path = write(tmp_path, "notes.txt", b"Body text.")
    chunks = [
        Chunk(source_id=source_id, source_type="text", chunk_index=0, text="a", section_path=[]),
        Chunk(source_id=source_id, source_type="text", chunk_index=1, text="b", section_path=[]),
    ]

    result = await service().ingest(
        path,
        text_metadata(source_id),
        ChunkConfig(),
        chunker=StubChunker(chunks),
        notebook_id=uuid.uuid4(),
    )

    assert result == chunks


async def test_ingest_raises_chunker_error_on_the_first_invalid_chunk(tmp_path):
    source_id = uuid.uuid4()
    path = write(tmp_path, "notes.txt", b"Body text.")
    good = Chunk(source_id=source_id, source_type="text", chunk_index=0, text="a", section_path=[])
    # pdf source_type with no page_number: a genuinely incomplete chunk.
    bad = Chunk(source_id=source_id, source_type="pdf", chunk_index=1, text="b", section_path=[])

    with pytest.raises(ChunkerError, match="page_number"):
        await service().ingest(
            path,
            text_metadata(source_id),
            ChunkConfig(),
            chunker=StubChunker([good, bad]),
            notebook_id=uuid.uuid4(),
        )


async def test_a_web_chunk_missing_its_url_is_filled_in_from_the_document_before_validation(
    tmp_path,
):
    source_id = uuid.uuid4()
    path = write(tmp_path, "source.html", PAGE)
    meta = web_metadata(source_id, "https://example.com/final")
    chunk = Chunk(
        source_id=source_id, source_type="web", chunk_index=0, text="a", section_path=[], url=None
    )

    (result,) = await service().ingest(
        path, meta, ChunkConfig(), chunker=StubChunker([chunk]), notebook_id=uuid.uuid4()
    )

    assert result.url == "https://example.com/final"
