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
from typing import Literal, TypedDict

from pydantic import BaseModel, Field, model_validator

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


# What joins two blocks in a document's canonical text. Its own constant rather than
# the chunkers' `JOIN`: that one decides how a chunk *reads*, this one fixes what an
# evidence offset *means*, and changing the first must never move the second.
CANONICAL_SEPARATOR = "\n\n"


class CanonicalText(BaseModel):
    """A document's blocks as one string, and where each block starts in it.

    The coordinate system for `Chunk.char_start`/`char_end` and for evaluation
    evidence spans (`evaluation.md` §3.1). It depends only on the loader's output,
    never on a chunker, which is what lets a label survive re-chunking: two
    chunkers over the same frozen document report offsets into the same string.
    """

    text: str
    # block_starts[i] is where document.blocks[i].text begins; it runs for
    # len(block.text) characters, verbatim.
    block_starts: list[int]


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

    def canonical(self) -> CanonicalText:
        """Every `block.text`, verbatim and in order, joined by `CANONICAL_SEPARATOR`.

        Verbatim — not stripped, not re-joined the way a chunk is — so an offset
        means the same character to every chunker. Blank blocks are kept for the
        same reason: dropping one would shift every later offset.
        """
        starts: list[int] = []
        cursor = 0
        for block in self.blocks:
            starts.append(cursor)
            cursor += len(block.text) + len(CANONICAL_SEPARATOR)
        text = CANONICAL_SEPARATOR.join(block.text for block in self.blocks)
        return CanonicalText(text=text, block_starts=starts)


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
    # The half-open range `[char_start, char_end)` of `LoadedDocument.canonical()`
    # this chunk was cut from — what evaluation overlaps evidence spans against
    # (`evaluation.md` §3.1). Optional so points stored before offsets existed still
    # validate back into a `Chunk`; every chunker sets both.
    #
    # The range covers the chunk's *source*, which is not always its exact text: a
    # chunk re-joins pieces with "\n\n" where the document had other whitespace,
    # and a table piece repeats a caption and header row that live elsewhere in the
    # document. Carried-over overlap IS inside the range — it is contiguous source.
    char_start: int | None = None
    char_end: int | None = None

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


class SparseVector(BaseModel):
    """A sparse vector: only the non-zero dimensions, as two parallel lists."""

    indices: list[int]  # token ids (hashes)
    values: list[float]  # term frequency; see the class docstring

    @model_validator(mode="after")
    def validate_parallel(self) -> "SparseVector":
        """The one invariant a sparse vector has.

        Deliberately not a dimension check like `EmbeddingService`'s: a sparse vector
        has no fixed width — it is as long as the chunk has distinct terms, so two
        chunks legitimately produce different lengths.
        """
        if len(self.indices) != len(self.values):
            raise ValueError(
                f"SparseVector indices and values must be parallel: "
                f"{len(self.indices)} indices, {len(self.values)} values"
            )
        return self

    @property
    def is_empty(self) -> bool:
        """True when the encoder found no indexable term (all stopwords, or symbols only)."""
        return not self.indices


# ---------------------------------------------------------------------------
# Retrieval-Augmented Generation (RAG) engine I/O
# ---------------------------------------------------------------------------


class ScoredChunk(BaseModel):
    """A chunk plus the score a retriever assigned it.

    The engine never needs to do arithmetic on the scores, so a retriever can
    return them in any range it wants. The engine only sorts and filters them,
    so the only requirement is that the scores are comparable to each other.
    """

    chunk: Chunk
    score: float

    source: Literal['dense', 'sparse', 'rrf', 'rerank', 'graph']

    # The chunk's stored dense vector, when the retriever read it back. It is the
    # embedding of `chunk.text` by the notebook's live model (D38 keeps one model per
    # collection), which is exactly what the citation verifier would otherwise
    # re-embed on every answer — so the verifier takes it instead (D46). Excluded from
    # dumps and reprs: a thousand floats per chunk is noise in an eval result file.
    dense_vector: list[float] | None = Field(default=None, exclude=True, repr=False)


class ChatTurn(BaseModel):
    """One message of a conversation, as the engine sees it.

    The route maps its `ChatMessage` rows onto this (constraint 5: no ORM object
    crosses into `rag/`). Role and text only — citations, ids and timestamps are
    application state the engine has no use for when reading a conversation back.
    """

    role: Literal["user", "assistant"]
    content: str


class RetrievalConfig(BaseModel):
    """The rules a retriever obeys, injected rather than read from the environment.

    `rag/` reads no settings of its own (CLAUDE.md, enforced constraint 2): the
    worker maps `config.InferenceSettings` onto this and hands it over, which is
    also what lets a test drive a 1-byte size cap without touching a .env file.
    The defaults mirror `InferenceSettings` so `eval/` and a CLI backfill behave
    like production without repeating the mapping.
    """

    # How much of the conversation (cl100k tokens, newest first) the condenser may read
    # to make a follow-up self-contained. 0 turns condensing off — a config field rather
    # than a missing collaborator, so eval can run the same pipeline both ways.
    condense_history_max_tokens: int = 2000

    rewrite_strategy: Literal["hyde", "multi-query", "none"] = "hyde"
    multi_query_count: int = 3

    dense_enabled: bool = True
    dense_top_k: int = 10
    sparse_enabled: bool = True
    sparse_top_k: int = 10

    fusion_strategy: Literal["rrf", "none"] = "rrf"
    rrf_k: int = 60

    rerank_strategy: Literal["cohere", "bge", "none"] = "none"
    rerank_top_k: int = 5
    rerank_threshold: float = 0.0

    final_top_k: int = 10

    @model_validator(mode="after")
    def validate_vectors(self) -> "RetrievalConfig":
        """Validate that the config is internally consistent.

        The engine never needs to do arithmetic on the scores, so a retriever can
        return them in any range it wants. The engine only sorts and filters them,
        so the only requirement is that the scores are comparable to each other.
        """
        if self.dense_enabled and self.sparse_enabled and self.fusion_strategy == "none":
            raise ValueError(
                "fusion_strategy must be 'rrf' when both dense and sparse are enabled"
            )

        if not self.dense_enabled and not self.sparse_enabled:
            raise ValueError("At least one of dense or sparse must be enabled")

        if self.fusion_strategy == "rrf" and not all([self.dense_enabled, self.sparse_enabled]):
            raise ValueError(
                "fusion_strategy 'rrf' requires both dense and sparse to be enabled"
            )
        
        return self

    @model_validator(mode="after")
    def validate_rerank(self) -> "RetrievalConfig":
        """Validate that the rerank config is internally consistent.

        The engine never needs to do arithmetic on the scores, so a retriever can
        return them in any range it wants. The engine only sorts and filters them,
        so the only requirement is that the scores are comparable to each other.
        """
        if self.rerank_strategy != "none":
            if self.rerank_top_k <= 0:
                raise ValueError("rerank_top_k must be greater than 0 when rerank is enabled")
            if self.rerank_threshold < 0.0:
                raise ValueError("rerank_threshold must be non-negative when rerank is enabled")
        
        return self

    @model_validator(mode="after")
    def validate_final_top_k(self) -> "RetrievalConfig":
        """Validate that the final_top_k is internally consistent.

        The engine never needs to do arithmetic on the scores, so a retriever can
        return them in any range it wants. The engine only sorts and filters them,
        so the only requirement is that the scores are comparable to each other.
        """
        if self.final_top_k <= 0:
            raise ValueError("final_top_k must be greater than 0")

        if self.final_top_k > self.rerank_top_k and self.rerank_strategy != "none":
            raise ValueError("final_top_k must be less than or equal \
                             to rerank_top_k when rerank is enabled")
        
        return self


class StageTimings(BaseModel):
    """How long each retrieval stage took, in milliseconds (`evaluation.md` §4.4).

    Milliseconds, and the field names say so: a bare `float` on a field called
    `rerank_top_k` is how a duration ends up compared against a count without
    anything failing. §4.4 requires `rewrite_ms` / `search_ms` / `rerank_ms` on every
    eval run, because a config that gains 0.02 precision for 3x latency is a
    regression and only reporting both makes that visible.

    `generate_ms` is deliberately absent: generation happens after retrieval returns,
    so `GenerationService` reports its own and the harness sums them. A field the
    retrieval pipeline can only ever leave at 0.0 would read as "generation was
    free".

    A stage that did not run stays 0.0 — that is honest here, because it is the
    duration of something that did not happen, not a missing measurement.

    `embed_ms` is the query encoding (dense embedding and BM25) and `search_ms` the
    Qdrant round trips alone. They were one number until the embedder became a
    remote API (Cloudflare Workers AI, D38): a local Ollama embeds a query in a few
    milliseconds, a hosted one in a network round trip, and a `search_ms` that hid
    the difference pointed the latency budget at Qdrant for a cost it did not incur.
    """

    condense_ms: float = 0.0
    rewrite_ms: float = 0.0
    embed_ms: float = 0.0
    search_ms: float = 0.0
    rerank_ms: float = 0.0

    @property
    def total_ms(self) -> float:
        return (
            self.condense_ms + self.rewrite_ms + self.embed_ms + self.search_ms + self.rerank_ms
        )


class RetrievalState(TypedDict):
    """The state a retriever returns to the engine, which the engine returns to the caller.

    The engine never needs to do arithmetic on the scores, so a retriever can
    return them in any range it wants. The engine only sorts and filters them,
    so the only requirement is that the scores are comparable to each other.
    """

    original_query: str
    notebook_id: uuid.UUID
    rewritten_query: list[str]
    search_results: list[ScoredChunk]
    reranked_results: list[ScoredChunk]
    final_results: list[ScoredChunk]
    # A source subset applied inside Qdrant (D29), not a free-form filter dict: a dict
    # invites conditions that get applied to results afterwards, which breaks top-k.
    source_ids: list[uuid.UUID] | None
    retrieval_config: RetrievalConfig


class RetrievalResult(BaseModel):
    """The result a retriever returns to the engine, which the engine returns to the caller.

    The engine never needs to do arithmetic on the scores, so a retriever can
    return them in any range it wants. The engine only sorts and filters them,
    so the only requirement is that the scores are comparable to each other.
    """

    chunks: list[ScoredChunk]
    original_query: str
    # What was rewritten and reranked against: `original_query` made self-contained
    # from the conversation, or `original_query` itself when nothing was condensed.
    standalone_query: str
    rewritten_query: list[str]
    config: RetrievalConfig
    timings: StageTimings
    candidate_count: int # The number of candidates retrieved before reranking and final filtering.
    source_ids: list[uuid.UUID] | None = None


# ---------------------------------------------------------------------------
# Generation I/O (architecture.md §5.3)
# ---------------------------------------------------------------------------


class Citation(BaseModel):
    """One claim and the chunks that support it.

    `index` is the `[n]` marker as it appears in `CitedAnswer.answer_text`, and `n`
    is the 1-based position of a chunk in the context the model was given. It is
    also `chat_citations.ordinal`, which is unique per message — so there is exactly
    one citation per marker, and a marker used by two sentences produces one
    citation whose claim names both. Numbering the citations independently of the
    markers would leave the text pointing at `[3]` while the third row said
    something else.

    `source_ids` is parallel to `source_chunk_ids`: chunk i came from source i. A
    claim can rest on chunks from two documents, which is exactly what
    `chat_citation_chunks` records one row per.
    """

    index: int = Field(ge=1)
    claim: str
    source_chunk_ids: list[uuid.UUID]
    source_ids: list[uuid.UUID]
    # 0.0 until a verifier has run. Not None: "not verified" and "verified at 0.0"
    # are told apart by `verified`, and a float that is sometimes None makes every
    # consumer branch for a case the pair already covers.
    confidence: float = 0.0
    verified: bool = False


class CitedAnswer(BaseModel):
    """A finished answer: the text, what justifies it, and what it cost in time.

    `chunks_used` is the context the model actually saw after the token budget was
    applied — not everything retrieval returned. That is the list a citation's `[n]`
    indexes into, so storing anything wider would make the markers lie.
    """

    answer_text: str
    citations: list[Citation] = Field(default_factory=list)
    chunks_used: list[ScoredChunk] = Field(default_factory=list)
    model_name: str
    generation_time_ms: int = 0
    # True when the model was never called because retrieval returned nothing. The
    # answer is then the refusal below, and it is not a failure — it is the grounded
    # behaviour, and the caller may want to say so differently in the UI.
    abstained: bool = False


class StatusStage(enum.StrEnum):
    """What a `status` event says is happening. The wire values of architecture.md §7.2."""

    RETRIEVING = "retrieving"
    GENERATING = "generating"
    VERIFYING = "verifying"


class StatusEvent(BaseModel):
    type: Literal["status"] = "status"
    stage: StatusStage


class TokenEvent(BaseModel):
    type: Literal["token"] = "token"
    # Carries its own spacing: the client concatenates and never re-joins, because
    # only the model knows whether a piece starts a new word.
    text: str


class CitationEvent(BaseModel):
    type: Literal["citation"] = "citation"
    citation: Citation
    # True when a `CitationVerifiedEvent` for the same `index` will follow. The
    # citation is sent the moment the text is finished, before its score is in, so
    # the UI can draw the chip — and let the user move on — without waiting for the
    # verifier; `verified=False` on a pending citation means "not yet", not "failed".
    pending: bool = False


class CitationVerifiedEvent(BaseModel):
    """The same citation again, with `confidence` and `verified` filled in.

    The whole citation rather than just the two numbers: a consumer replaces by
    `index`, and a partial update is one it has to merge.
    """

    type: Literal["citation_verified"] = "citation_verified"
    citation: Citation


# What `GenerationService` yields while streaming. A tagged union rather than one
# model with optional payloads, so a handler that forgets a branch fails at the
# match instead of reading a None. `done` is deliberately not here: only the caller
# that persisted the message knows its id (services/chat_answers.py).
AnswerStreamEvent = StatusEvent | TokenEvent | CitationEvent | CitationVerifiedEvent


class GenerationConfig(BaseModel):
    """The rules generation obeys, injected rather than read from the environment.

    Same contract as `RetrievalConfig` and `ChunkConfig`: `rag/` reads no settings of
    its own (CLAUDE.md, enforced constraint 2), and the defaults mirror
    `config.InferenceSettings` so `eval/` and a CLI reproduce production without
    repeating the mapping.
    """

    # How much of the retrieved context reaches the prompt, in cl100k tokens. The
    # budget is enforced by dropping whole chunks from the end of the ranked list,
    # never by truncating one: half a chunk is a citation that points at text the
    # model never saw.
    max_context_tokens: int = 6000
    tokenizer: str = "cl100k_base"
    # How many turns of the conversation go into the generation prompt. Distinct
    # from `RetrievalConfig.condense_history_max_tokens`, which decides what is
    # *searched* for — a model answering "and the second one?" needs the previous
    # turn even though retrieval already resolved it into a standalone question.
    history_turns: int = 6
    verify_citations: bool = True
    # D6: cosine similarity between the claim and the chunk it cites. 0.75 is the
    # documented default; below it the claim is shown with `verified: false` rather
    # than dropped, because a claim the UI dims is more honest than one it hides.
    verification_threshold: float = 0.75
