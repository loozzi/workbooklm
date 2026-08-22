# /src/rag/schemas.py
"""The types every `rag/` boundary trades in.

Pydantic, not dataclasses or dicts, so `eval/`, `scripts/` and an API route all
exercise the same engine unmodified — a dict would let each caller invent its own
key names and the offline quality number would stop describing production.

Nothing here is an ORM object and nothing here becomes a table. A LoadedDocument
lives between `load()` and `chunk()` inside one ingest call and is then discarded:
it is fully re-derivable from the blob in object storage, and it carries neither a
status nor an owner, which is the test for what belongs in Postgres. What survives
is the chunk payload in Qdrant (§4.2) and a few document-level facts written into
`sources.metadata_json`.
"""

import enum
import uuid
from typing import Literal

from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Errors (architecture.md §9)
# ---------------------------------------------------------------------------


class RAGError(Exception):
    """Base for every failure the engine raises.

    The engine never raises an HTTP exception, because it does not know it is behind
    HTTP. The API maps these to status codes and the worker maps them to source/job
    status transitions, which is what lets the same failure be a 422 in one caller
    and a `retry_count += 1` in another.
    """


class LoaderError(RAGError):
    """A source could not be parsed into blocks."""


# `RAGError` lives here rather than in a `rag/exceptions.py` because `LoaderError` is
# the only subtype that exists so far and a module holding one class is scaffolding
# ahead of need. Split it out when ChunkerError/EmbeddingError/VectorStoreError land.


# ---------------------------------------------------------------------------
# Loader I/O
# ---------------------------------------------------------------------------


class BlockType(enum.StrEnum):
    """What a block *is*, decided by the loader so the chunker never re-parses.

    A structural chunker needs to know a heading from body text to build sections,
    and a table chunker needs to know a table from a paragraph so it can keep it
    whole. Recovering either from raw text downstream means guessing at information
    the PDF already stated through font size and ruling lines.
    """

    HEADING = "heading"
    PARAGRAPH = "paragraph"
    TABLE = "table"


class ContentBlock(BaseModel):
    """One contiguous run of text with the provenance a citation needs.

    `page_number` and `section_path` exist to reach the Qdrant point payload intact
    (§4.2) — they are the difference between "the answer is in this document" and
    "the answer is on page 12 under 3.2 Architecture".
    """

    text: str
    block_type: BlockType = BlockType.PARAGRAPH
    # 1-based, matching what a reader sees in a PDF viewer rather than the 0-based
    # index PyMuPDF uses. None for formats that have no pages (web, text).
    page_number: int | None = None
    # The heading trail above this block, outermost first. A list rather than the
    # rendered "A > B > C" string so the separator is chosen once, at the point of
    # display, instead of being baked into every stored payload.
    section_path: list[str] = Field(default_factory=list)
    # Only meaningful for HEADING blocks: 1 = largest heading size in the document.
    heading_level: int | None = None


class SourceMetadata(BaseModel):
    """What a loader is told about the file it is opening (§5.1 `load()`).

    `source_type` is a Literal, not `models.SourceType`: importing the ORM enum would
    make `rag/` depend on `models/`, and the mapping from a Source row to this object
    is the caller's job. The two vocabularies are kept in step by the fact that
    adding a source type means adding a loader here anyway.
    """

    source_id: uuid.UUID
    source_type: Literal["pdf", "web", "text"]
    filename: str
    url: str | None = None


class LoadedDocument(BaseModel):
    """A parsed source: ordered blocks plus the document-level facts worth keeping."""

    source_id: uuid.UUID
    blocks: list[ContentBlock] = Field(default_factory=list)
    title: str | None = None
    page_count: int | None = None
    # Degradations that did not justify failing the load — a page with no extractable
    # text, a table pass that gave up. The worker surfaces these; a silent partial
    # parse is the failure mode that gets noticed weeks later as a missing answer.
    warnings: list[str] = Field(default_factory=list)

    @property
    def has_tables(self) -> bool:
        """Whether any block is a table (`IngestionService._select_chunker` branches on this).

        Computed rather than stored so it cannot disagree with `blocks` after a
        loader filters or a test constructs a document by hand.
        """
        return any(block.block_type is BlockType.TABLE for block in self.blocks)
