# /src/rag/ingestion/chunkers/base.py

from typing import Protocol

from rag.schemas import Chunk, ChunkConfig, ChunkerError, LoadedDocument


class ChunkerProtocol(Protocol):
    """A chunker is a callable that splits a document into chunks (architecture.md §5.1)."""

    def chunk(self, document: LoadedDocument, config: ChunkConfig) -> list[Chunk]:
        """Split a loaded document into chunks with full provenance."""
        ...


def validate_chunk(chunk: Chunk) -> None:
    """Reject a chunk before it reaches embedding (chunk-metadata-contract.md)."""
    label = f"chunk {chunk.source_id}#{chunk.chunk_index}"

    if chunk.chunk_index < 0:
        raise ChunkerError(f"{label}: chunk_index must be >= 0, got {chunk.chunk_index}")

    if not chunk.text.strip():
        raise ChunkerError(f"{label}: text is empty")

    if chunk.source_type == "pdf" and chunk.page_number is None:
        raise ChunkerError(f"{label}: pdf chunk has no page_number")

    if chunk.source_type == "web" and chunk.url is None:
        raise ChunkerError(f"{label}: web chunk has no url")

    if (chunk.char_start is None) != (chunk.char_end is None):
        raise ChunkerError(f"{label}: char_start and char_end must be set together")
    if (
        chunk.char_start is not None
        and chunk.char_end is not None
        and not 0 <= chunk.char_start < chunk.char_end
    ):
        raise ChunkerError(f"{label}: invalid char range [{chunk.char_start}, {chunk.char_end})")

    if chunk.source_type in ("pdf", "web") and not chunk.section_path:
        raise ChunkerError(f"{label}: {chunk.source_type} chunk has an empty section_path")


def rooted_section_path(
    path: list[str], source_type: str, title: str | None
) -> list[str]:
    """`path`, or `[title]` when no heading governs a pdf/web chunk."""
    if path or source_type == "text" or not title:
        return list(path)
    return [title]
