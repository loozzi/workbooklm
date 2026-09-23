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
    """The ingestion service is responsible for ingesting documents into the system.

    It handles the entire ingestion process, including loading, chunking, and storing
    the document and its metadata.
    """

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
        # Optional, and its absence means dense-only points. The collection reserves
        # a `sparse` slot either way (§4.2), so turning sparse on later is a matter of
        # re-ingesting, not of migrating a collection.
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
        """Map a source_type to the chunker that splits it (architecture.md §5.1).

        pdf and web share `StructuralChunker`: both loaders go through
        `markdown.to_blocks`, so the chunker sees the same typed blocks from either,
        tables included (D30). `text` has no headings to follow and stays on the
        baseline. `document` is unused today and kept in the signature so a dispatch
        that does turn on content is a new `case`, not a change every caller follows.
        """
        match source_type:
            case "pdf" | "web":
                return StructuralChunker(source_type)
            case _:
                return RecursiveChunker(source_type)  # type: ignore[arg-type]  # Literal, checked by SourceMetadata

    async def ingest(
        self,
        file_path: Path,
        source_metadata: SourceMetadata,
        chunk_config: ChunkConfig,
        notebook_id: uuid.UUID,
        chunker: ChunkerProtocol | None = None,
        embedding_service: EmbeddingService | None = None,
    ) -> list[Chunk]:
        """load -> chunk -> validate -> embed -> store.

        `chunker` stays an optional caller-supplied argument on top of
        `_select_chunker`: a test double, and an `eval/` run comparing two chunkers
        over the identical pipeline, both need to override the selection, and that
        comparison is the entire reason the baseline chunker is deliberately dumb.
        Production passes nothing and gets the selector's answer.

        `embedding_service` overrides the constructor's for this one call, the same
        way. The service is built once per worker process, but the embedder that
        records usage carries the job's sink, so it can only be built per job — the
        worker passes that per-job wrapper here. eval/ and CLIs pass nothing.

        `notebook_id` is a separate parameter rather than a `SourceMetadata` field:
        `SourceMetadata` is what a loader needs to read the file, and a loader never
        needs to know which notebook it belongs to (§4.1); the collection it's
        stored under is the caller's concern.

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
        # Load -> Chunk -> Validate -> Embed -> Store
        loader = self._select_loader(source_metadata.source_type)
        # Both loading and chunking are synchronous by design (LoaderProtocol's
        # docstring: "the worker runs loaders in a thread when it needs to yield").
        # This is that thread. Without it, parsing a 200-page PDF blocks the worker's
        # event loop for seconds and every other job on that worker stops dead —
        # including the awaits that would otherwise be overlapping their embedding
        # calls with this one.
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
        # Trim what the upsert could not overwrite: a previous ingest of this source
        # that produced more chunks (another chunker, another chunk_size) left points
        # past the new last index. After the upsert rather than a full delete before
        # it, so a re-ingest never has a window where the source has no points at
        # all, and a failed upsert leaves the previous version whole instead of
        # leaving nothing.
        await self._vector_store.delete_source(
            notebook_id,
            source_metadata.source_id,
            from_index=len(chunks),
        )

        return chunks


    async def _encode_sparse(self, texts: list[str]) -> list[SparseVector] | None:
        """BM25-encode chunk texts off the event loop, or None when sparse is off.

        `to_thread` for the same reason the loader and chunker use it: the encoder is
        synchronous and CPU-bound, so calling it inline would stall every other job on
        this worker — including the embedding calls that should be overlapping with it.
        """
        if self._sparse_encoder is None:
            return None
        return await asyncio.to_thread(self._sparse_encoder.encode_documents, texts)
