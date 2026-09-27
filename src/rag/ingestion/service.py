# /src/rag/ingestion/service.py

import asyncio
import uuid
from pathlib import Path

from rag.ingestion.chunkers.base import ChunkerProtocol, validate_chunk
from rag.ingestion.chunkers.recursive import RecursiveChunker
from rag.ingestion.chunkers.structural import StructuralChunker
from rag.ingestion.loaders.base import LoaderProtocol
from rag.ingestion.loaders.pdf_loader import PdfLoader
from rag.ingestion.loaders.text_loader import TextLoader
from rag.ingestion.loaders.web_loader import WebLoader
from rag.retrieval.embeddings import EmbeddingService
from rag.retrieval.sparse_encoder import SparseEncoder
from rag.retrieval.vector_store import VectorStore
from rag.schemas import Chunk, ChunkConfig, LoadedDocument, SourceMetadata, SparseVector


class IngestionService:
    """The ingestion service is responsible for ingesting documents into the system."""

    def __init__(
        self,
        embedding_service: EmbeddingService,
        vector_store: VectorStore,
        embedding_dimension: int,
        sparse_encoder: SparseEncoder | None = None,
    ) -> None:
        self._embedding_service = embedding_service
        self._vector_store = vector_store
        self._embedding_dimension = embedding_dimension
        self._sparse_encoder = sparse_encoder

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

    def _select_chunker(self, source_type: str, document: LoadedDocument) -> ChunkerProtocol:
        """Map a source_type to the chunker that splits it (architecture.md §5.1)."""
        match source_type:
            case "pdf" | "web":
                return StructuralChunker(source_type)
            case _:
                return RecursiveChunker(source_type)  # type: ignore[arg-type]

    async def ingest(
        self,
        file_path: Path,
        source_metadata: SourceMetadata,
        chunk_config: ChunkConfig,
        notebook_id: uuid.UUID,
        chunker: ChunkerProtocol | None = None,
        embedding_service: EmbeddingService | None = None,
    ) -> list[Chunk]:
        """load -> chunk -> validate -> embed -> store."""
        loader = self._select_loader(source_metadata.source_type)
        document = await asyncio.to_thread(loader.load, file_path, source_metadata)

        chunker = chunker or self._select_chunker(source_metadata.source_type, document)
        chunks = await asyncio.to_thread(chunker.chunk, document, chunk_config)
        for chunk in chunks:
            if chunk.source_type == "web" and chunk.url is None:
                chunk.url = document.url
            validate_chunk(chunk)

        texts = [chunk.text for chunk in chunks]
        embedder = embedding_service or self._embedding_service
        vectors = await embedder.abatch_embed(
            texts, dimension=self._embedding_dimension
        )
        sparse_vectors = await self._encode_sparse(texts)

        await self._vector_store.ensure_collection(
            notebook_id=notebook_id,
            dense_size=self._embedding_dimension,
        )

        await self._vector_store.upsert_chunks(
            notebook_id=notebook_id,
            chunks=chunks,
            vectors=vectors,
            sparse_vectors=sparse_vectors,
        )
        await self._vector_store.delete_source(
            notebook_id,
            source_metadata.source_id,
            from_index=len(chunks),
        )

        return chunks

    async def _encode_sparse(self, texts: list[str]) -> list[SparseVector] | None:
        """BM25-encode chunk texts off the event loop, or None when sparse is off."""
        if self._sparse_encoder is None:
            return None
        return await asyncio.to_thread(self._sparse_encoder.encode_documents, texts)
