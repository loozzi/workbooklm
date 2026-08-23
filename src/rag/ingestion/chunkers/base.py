# /src/rag/ingestion/chunkers/base.py

from typing import Protocol

from rag.schemas import Chunk, ChunkConfig, ChunkerError, LoadedDocument


class ChunkerProtocol(Protocol):
    """A chunker is a callable that splits a document into chunks (architecture.md §5.1).

    Deliberately synchronous, matching `LoaderProtocol`'s reasoning: chunking is
    deterministic and CPU-bound, and an `async def` here would be a lie that still
    blocks the event loop while forcing every caller into an async context for
    nothing.
    """

    def chunk(self, document: LoadedDocument, config: ChunkConfig) -> list[Chunk]:
        """Split a loaded document into chunks with full provenance.

        Args:
            document (LoadedDocument): The document to chunk.
            config (ChunkConfig): The configuration for the chunking process.

        Returns:
            list[Chunk]: The document's chunks, in order.
        """
        ...


def validate_chunk(chunk: Chunk) -> None:
    """Reject a chunk before it reaches embedding (chunk-metadata-contract.md).

    A separate function rather than a Pydantic `model_validator` on `Chunk` itself:
    a model validator would make it impossible to even construct a
    momentarily-incomplete chunk mid-build, which fights how a chunker that
    assembles a chunk incrementally (e.g. a future table-aware chunker) naturally
    works. Keeping validation an explicit step also matches "every chunk carries X"
    (the schema) and "a validator rejects" (a behavior) as two separate concerns.

    Most required fields (`source_id`, `source_type`, `chunk_index`, `text`,
    `section_path`) are already enforced by `Chunk` having no defaults for them —
    Pydantic refuses to construct one without them. What is left here is what the
    type system cannot express: fields required only for one `source_type`, and
    invariants on values that are individually valid types but not valid content.

    Raises:
        ChunkerError: `chunk` is missing a field its `source_type` requires.
    """
    label = f"chunk {chunk.source_id}#{chunk.chunk_index}"

    if chunk.chunk_index < 0:
        raise ChunkerError(f"{label}: chunk_index must be >= 0, got {chunk.chunk_index}")

    if not chunk.text.strip():
        raise ChunkerError(f"{label}: text is empty")

    if chunk.source_type == "pdf" and chunk.page_number is None:
        raise ChunkerError(f"{label}: pdf chunk has no page_number")

    if chunk.source_type == "web" and chunk.url is None:
        raise ChunkerError(f"{label}: web chunk has no url")

    # section_path is always present (Chunk requires it), and an empty list is a
    # legitimate fact about a flat document — not something to reject here.
