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

    # Offsets are optional (points stored before they existed), but half a range is
    # never a legitimate state — it is a chunker that set one field and forgot the
    # other, and evaluation would read it as a chunk that overlaps nothing.
    if (chunk.char_start is None) != (chunk.char_end is None):
        raise ChunkerError(f"{label}: char_start and char_end must be set together")
    if (
        chunk.char_start is not None
        and chunk.char_end is not None
        and not 0 <= chunk.char_start < chunk.char_end
    ):
        raise ChunkerError(f"{label}: invalid char range [{chunk.char_start}, {chunk.char_end})")

    # "section_path populated for every chunk" holds literally for pdf and web: a
    # chunk no heading governs (a cover page, a whole flat web page) is rooted at the
    # document title by `rooted_section_path`, so an empty path here means a chunker
    # forgot to do that. `text` is exempt — a .txt file has no headings and its title
    # is only its filename, so `[]` stays the honest answer there.
    if chunk.source_type in ("pdf", "web") and not chunk.section_path:
        raise ChunkerError(f"{label}: {chunk.source_type} chunk has an empty section_path")


def rooted_section_path(
    path: list[str], source_type: str, title: str | None
) -> list[str]:
    """`path`, or `[title]` when no heading governs a pdf/web chunk.

    Only the empty case is rooted: prefixing the title to every path would put the
    document's name in front of each section heading for nothing, since `source_id`
    already says which document a chunk came from. What the root buys is a citation
    that can still say *where* for the text before the first heading.
    """
    if path or source_type == "text" or not title:
        return list(path)
    return [title]
