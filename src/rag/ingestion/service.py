# /src/rag/ingestion/service.py

from pathlib import Path

from rag.ingestion.chunkers.base import ChunkerProtocol, validate_chunk
from rag.ingestion.loaders.base import LoaderProtocol
from rag.ingestion.loaders.pdf_loader import PdfLoader
from rag.ingestion.loaders.text_loader import TextLoader
from rag.ingestion.loaders.web_loader import WebLoader
from rag.retrieval.vector_store import VectorStore
from rag.schemas import Chunk, ChunkConfig, SourceMetadata


class IngestionService:
    """The ingestion service is responsible for ingesting documents into the system.

    It handles the entire ingestion process, including loading, chunking, and storing
    the document and its metadata.
    """

    def __init__(
        self,
        embedding_service: any,
        vector_store: VectorStore,
    ) -> None:
        self._embedding_service = embedding_service
        self._vector_store = vector_store

    def _select_loader(self, source_type: str) -> LoaderProtocol:
        """Map a source_type to the loader that reads it (architecture.md §4.1)."""
        match source_type:
            case "pdf":
                return PdfLoader()
            case "text":
                return TextLoader()
            case "web":
                return WebLoader()
            case unknown:
                raise ValueError(f"No loader for source_type {unknown!r}")

    async def ingest(
        self,
        file_path: Path,
        source_metadata: SourceMetadata,
        chunk_config: ChunkConfig,
        chunker: ChunkerProtocol,
    ) -> list[Chunk]:
        """load -> chunk -> validate. Embedding and upsert are not implemented yet.

        `chunker` is a caller-supplied argument rather than an internal
        `_select_chunker` (architecture.md §5.1's eventual shape): no concrete
        `ChunkerProtocol` implementation exists yet
        (chunk-metadata-contract.md), so there is nothing for a selector to
        return today.

        This method is framework-agnostic. It receives a file path and metadata;
        the caller (worker or CLI) handles DB updates and file retrieval from
        object storage.

        Raises:
            LoaderError: If the file cannot be parsed.
            ChunkerError: If a chunk returned by `chunker` is incomplete for its
                source_type. Raised on the first invalid chunk — a silently-partial
                ingest (some chunks embedded, some dropped) is worse than the whole
                source failing and being retried.
        """
        loader = self._select_loader(source_metadata.source_type)
        document = loader.load(file_path, source_metadata)

        chunks = chunker.chunk(document, chunk_config)
        for chunk in chunks:
            if chunk.source_type == "web" and chunk.url is None:
                chunk.url = document.url
            validate_chunk(chunk)

        return chunks
