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


class ChunkerError(RAGError):
    """A chunk is missing a field its source_type requires (§9, chunk-metadata-contract.md)."""


# `RAGError` lives here rather than in a `rag/exceptions.py` because splitting it out
# for two subtypes is scaffolding ahead of need. Split it out when
# EmbeddingError/VectorStoreError land too.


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
    # The URL actually read (after redirects), for web sources only. None for pdf/text.
    # A chunker (or IngestionService, until one exists) copies this onto every chunk
    # so a web chunk's `url` has something correct to be set to.
    url: str | None = None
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


# ---------------------------------------------------------------------------
# Web fetch I/O (architecture.md D24, D25)
# ---------------------------------------------------------------------------


class WebLoaderMethod(enum.StrEnum):
    """How the bytes of a web page were obtained.

    Here rather than in `web_loader.py` because `FetchedPage` carries one, and a
    type that crosses the `rag/` boundary may not depend on the module that
    happens to produce it. `config.IngestionSettings.fetch_method` mirrors these
    values as a Literal — an operator sets a string, the engine works in this enum.
    """

    MANUAL = "manual"
    CRAWL4AI = "crawl4ai"
    JINA = "jina"


class WebFetchConfig(BaseModel):
    """The rules a fetch obeys, injected rather than read from the environment.

    `rag/` reads no settings of its own (CLAUDE.md, enforced constraint 2): the
    worker maps `config.IngestionSettings` onto this and hands it over, which is
    also what lets a test drive a 1-byte size cap without touching a .env file.
    The defaults mirror `IngestionSettings` so `eval/` and a CLI backfill behave
    like production without repeating the mapping.
    """

    method: WebLoaderMethod = WebLoaderMethod.MANUAL
    timeout_seconds: float = 15.0
    max_size_mb: int = 10
    max_redirects: int = 5
    jina_api_key: str | None = None
    # Sent on every request. A blank or browser-impersonating agent is what gets a
    # crawler blocked; naming the tool is what lets an operator whose site we read
    # find out who we are.
    user_agent: str = "WorkbookLM/0.1 (+https://github.com/workbooklm)"

    @property
    def max_size_bytes(self) -> int:
        return self.max_size_mb * 1024 * 1024


class FetchedPage(BaseModel):
    """What one fetch produced, by whichever method (D25).

    The bytes are handed back unmodified so the worker can archive them before
    anything parses them: `load()` then always reads a durable file, and a
    re-ingest reproduces the page as it was on the day it was added rather than
    silently substituting whatever the URL serves today.
    """

    # The FINAL url, after redirects — what was actually read, which is not
    # necessarily what was submitted.
    url: str
    content: bytes
    # "text/html" | "text/markdown" — decides how `load()` parses the archive, and
    # therefore which leaf name the worker gives it (`source.html` / `source.md`).
    content_type: str | None = None
    method: WebLoaderMethod

    @property
    def suffix(self) -> str:
        """The archive's file extension, which is the only thing `load()` needs.

        Derived here rather than in the worker so the two cannot disagree about
        what a Markdown archive is called.
        """
        return ".html" if (self.content_type or "").endswith("html") else ".md"


# A fixed, arbitrary UUID (generated once via uuid.uuid4()) used as the UUID5
# namespace for Chunk.point_id. It only needs to be constant and stable, not
# semantically tied to what it hashes — reusing uuid.NAMESPACE_URL would work
# too, but borrows a "this is a URL" connotation for a value that isn't one.
_CHUNK_POINT_ID_NAMESPACE = uuid.UUID("8cc2d933-9052-466d-82ea-534d34eead1e")


class Chunk(BaseModel):
    """One chunker output, carrying the provenance a citation and a Qdrant point need.

    `source_type` reuses `SourceMetadata`'s Literal, not a fresh string — one
    vocabulary, not two that can drift.

    `section_path` has no default of `[]`. A default that fills in silently is
    exactly how "empty for half your chunks" happens invisibly — a chunker that
    forgets to propagate it would produce valid, passing `Chunk` objects with
    garbage citations. Making it required forces every construction site to
    consciously decide what belongs there, even when the honest answer is an empty
    list for a flat .txt file.

    `page_number` and `url` default to `None` — they are genuinely absent for two of
    the three source types, and `validate_chunk` (chunkers/base.py) is what enforces
    they are present for the one each belongs to.

    `chunk_index` is zero-based and always present: it is the second half of the
    deterministic Qdrant point ID (D4, `UUID5(namespace, source_id + chunk_index)`),
    so its type and presence matter beyond this chunk alone.
    """

    source_id: uuid.UUID
    source_type: Literal["pdf", "web", "text"]
    chunk_index: int
    text: str
    section_path: list[str]
    page_number: int | None = None
    url: str | None = None

    @property
    def point_id(self) -> uuid.UUID:
        """The deterministic Qdrant point ID (§4.2, D4).

        The namespace is a constant so the same source_id + chunk_index always
        produces the same point_id, which is what lets an upsert overwrite an
        existing chunk instead of creating a duplicate.
        """
        return uuid.uuid5(
            _CHUNK_POINT_ID_NAMESPACE,
            f"{self.source_id}:{self.chunk_index}",
        )


class ChunkConfig(BaseModel):
    """The rules a chunker obeys, injected rather than read from the environment.

    `rag/` reads no settings of its own (CLAUDE.md, enforced constraint 2): the
    worker maps `config.IngestionSettings` onto this and hands it over, which is
    also what lets a test drive a 1-byte size cap without touching a .env file.
    The defaults mirror `IngestionSettings` so `eval/` and a CLI backfill behave
    like production without repeating the mapping.
    """

    chunk_size: int = 512
    chunk_overlap: int = 64
    min_chunk_size: int = 50
    tokenizer: str = "cl100k_base"
