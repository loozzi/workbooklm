# /tests/unit/rag/test_ingestion_service.py
"""IngestionService wires validate_chunk between chunk() and embedding.

No chunker or embedding implementation exists yet (chunk-metadata-contract.md), so
`chunker` is injected as a stub here — these tests prove the pipeline order (load ->
chunk -> validate) and the fail-fast behaviour, not a working chunker.
"""

import uuid
from pathlib import Path

import pytest

from rag.ingestion.chunkers.recursive import RecursiveChunker
from rag.ingestion.chunkers.structural import StructuralChunker
from rag.ingestion.service import IngestionService
from rag.schemas import (
    Chunk,
    ChunkConfig,
    ChunkerError,
    LoadedDocument,
    SourceMetadata,
    SparseVector,
)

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
        self.deleted: list[tuple] = []
        # Every write in order, so a test can assert the trim follows the upsert.
        self.calls: list[str] = []

    async def ensure_collection(self, notebook_id, dense_size: int) -> None:
        self.ensured.append((notebook_id, dense_size))

    async def upsert_chunks(self, notebook_id, chunks, vectors, sparse_vectors=None) -> None:
        self.upserted.append((notebook_id, chunks, vectors, sparse_vectors))
        self.calls.append("upsert")

    async def delete_source(self, notebook_id, source_id, *, from_index: int = 0) -> None:
        self.deleted.append((notebook_id, source_id, from_index))
        self.calls.append("delete")


class StubSparseEncoder:
    """A SparseEncoder double: one term per text, no model and no download."""

    def __init__(self) -> None:
        self.encoded: list[list[str]] = []

    def encode_documents(self, texts: list[str]) -> list[SparseVector]:
        self.encoded.append(texts)
        return [SparseVector(indices=[len(text)], values=[1.0]) for text in texts]


def text_metadata(source_id: uuid.UUID) -> SourceMetadata:
    return SourceMetadata(source_id=source_id, source_type="text", filename="notes.txt")


def web_metadata(source_id: uuid.UUID, url: str) -> SourceMetadata:
    return SourceMetadata(source_id=source_id, source_type="web", filename=url, url=url)


def write(tmp_path: Path, name: str, content: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(content)
    return path


def service(vector_store=None, sparse_encoder=None) -> IngestionService:
    return IngestionService(
        embedding_service=StubEmbeddingService(),
        vector_store=vector_store or StubVectorStore(),
        embedding_dimension=DIMENSION,
        sparse_encoder=sparse_encoder,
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


class RecordingEmbeddingService(StubEmbeddingService):
    def __init__(self) -> None:
        self.batches: list[list[str]] = []

    async def abatch_embed(self, texts: list[str], dimension: int) -> list[list[float]]:
        self.batches.append(texts)
        return await super().abatch_embed(texts, dimension)


async def test_an_embedder_passed_to_ingest_is_used_instead_of_the_constructor_s(tmp_path):
    """How the worker meters one job's embedding on a service built per process."""
    source_id = uuid.uuid4()
    path = write(tmp_path, "notes.txt", b"Body text.")
    chunks = [
        Chunk(source_id=source_id, source_type="text", chunk_index=0, text="a", section_path=[]),
    ]
    constructor_s = RecordingEmbeddingService()
    per_call = RecordingEmbeddingService()
    ingestion = IngestionService(
        embedding_service=constructor_s,
        vector_store=StubVectorStore(),
        embedding_dimension=DIMENSION,
    )

    await ingestion.ingest(
        path,
        text_metadata(source_id),
        ChunkConfig(),
        chunker=StubChunker(chunks),
        notebook_id=uuid.uuid4(),
        embedding_service=per_call,
    )

    assert per_call.batches == [["a"]]
    assert constructor_s.batches == []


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
        source_id=source_id,
        source_type="web",
        chunk_index=0,
        text="a",
        section_path=["Intro"],
        url=None,
    )

    (result,) = await service().ingest(
        path, meta, ChunkConfig(), chunker=StubChunker([chunk]), notebook_id=uuid.uuid4()
    )

    assert result.url == "https://example.com/final"


async def test_ingest_encodes_a_sparse_vector_per_chunk_and_upserts_it_with_the_dense_one(
    tmp_path,
):
    source_id = uuid.uuid4()
    path = write(tmp_path, "notes.txt", b"Body text.")
    chunks = [
        Chunk(
            source_id=source_id, source_type="text", chunk_index=0, text="alpha", section_path=[]
        ),
        Chunk(source_id=source_id, source_type="text", chunk_index=1, text="bb", section_path=[]),
    ]
    store = StubVectorStore()
    encoder = StubSparseEncoder()

    await service(vector_store=store, sparse_encoder=encoder).ingest(
        path,
        text_metadata(source_id),
        ChunkConfig(),
        chunker=StubChunker(chunks),
        notebook_id=uuid.uuid4(),
    )

    # The encoder sees chunk text, not the raw file: sparse and dense must describe
    # the same units or RRF is fusing two different things.
    assert encoder.encoded == [["alpha", "bb"]]
    _, _, vectors, sparse_vectors = store.upserted[0]
    assert len(sparse_vectors) == len(vectors) == 2
    assert [sv.indices for sv in sparse_vectors] == [[5], [2]]


async def test_ingest_without_a_sparse_encoder_upserts_dense_only(tmp_path):
    """Sparse off is a supported configuration, so the ingest path must not require one."""
    source_id = uuid.uuid4()
    path = write(tmp_path, "notes.txt", b"Body text.")
    chunk = Chunk(
        source_id=source_id, source_type="text", chunk_index=0, text="a", section_path=[]
    )
    store = StubVectorStore()

    await service(vector_store=store).ingest(
        path,
        text_metadata(source_id),
        ChunkConfig(),
        chunker=StubChunker([chunk]),
        notebook_id=uuid.uuid4(),
    )

    assert store.upserted[0][3] is None


# ---------------------------------------------------------------------------
# Chunker selection and re-ingest cleanup
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source_type", "expected"),
    [("pdf", StructuralChunker), ("web", StructuralChunker), ("text", RecursiveChunker)],
)
def test_the_selector_picks_structural_for_pdf_and_web_and_the_baseline_for_text(
    source_type, expected
):
    chunker = service()._select_chunker(source_type, LoadedDocument(source_id=uuid.uuid4()))

    assert isinstance(chunker, expected)
    assert chunker._source_type == source_type


async def test_ingest_trims_leftover_points_after_the_upsert_not_before(tmp_path):
    """D4 point IDs mean a shorter re-ingest overwrites 0..M-1 and orphans the rest."""
    source_id = uuid.uuid4()
    notebook_id = uuid.uuid4()
    store = StubVectorStore()
    chunks = [
        Chunk(source_id=source_id, source_type="text", chunk_index=i, text=t, section_path=[])
        for i, t in enumerate(["a", "b", "c"])
    ]

    await service(vector_store=store).ingest(
        write(tmp_path, "notes.txt", b"Body text."),
        text_metadata(source_id),
        ChunkConfig(),
        chunker=StubChunker(chunks),
        notebook_id=notebook_id,
    )

    assert store.calls == ["upsert", "delete"]
    assert store.deleted == [(notebook_id, source_id, 3)]
