# /src/rag/schemas.py

import enum
import uuid
from typing import Literal, TypedDict

from pydantic import BaseModel, Field, model_validator


class RAGError(Exception):
    """Base for every failure the engine raises."""


class LoaderError(RAGError):
    """A source could not be parsed into blocks."""


class ChunkerError(RAGError):
    """A chunk is missing a field its source_type requires (§9, chunk-metadata-contract.md)."""


class BlockType(enum.StrEnum):
    """What a block *is*, decided by the loader so the chunker never re-parses."""

    HEADING = "heading"
    PARAGRAPH = "paragraph"
    TABLE = "table"


class ContentBlock(BaseModel):
    """One contiguous run of text with the provenance a citation needs."""

    text: str
    block_type: BlockType = BlockType.PARAGRAPH
    page_number: int | None = None
    section_path: list[str] = Field(default_factory=list)
    heading_level: int | None = None


class SourceMetadata(BaseModel):
    """What a loader is told about the file it is opening (§5.1 `load()`)."""

    source_id: uuid.UUID
    source_type: Literal["pdf", "web", "text"]
    filename: str
    url: str | None = None


CANONICAL_SEPARATOR = "\n\n"


class CanonicalText(BaseModel):
    """A document's blocks as one string, and where each block starts in it."""

    text: str
    block_starts: list[int]


class LoadedDocument(BaseModel):
    """A parsed source: ordered blocks plus the document-level facts worth keeping."""

    source_id: uuid.UUID
    blocks: list[ContentBlock] = Field(default_factory=list)
    title: str | None = None
    page_count: int | None = None
    url: str | None = None
    warnings: list[str] = Field(default_factory=list)

    @property
    def has_tables(self) -> bool:
        """Whether any block is a table (`IngestionService._select_chunker` branches on this)."""
        return any(block.block_type is BlockType.TABLE for block in self.blocks)

    def canonical(self) -> CanonicalText:
        """Every `block.text`, verbatim and in order, joined by `CANONICAL_SEPARATOR`."""
        starts: list[int] = []
        cursor = 0
        for block in self.blocks:
            starts.append(cursor)
            cursor += len(block.text) + len(CANONICAL_SEPARATOR)
        text = CANONICAL_SEPARATOR.join(block.text for block in self.blocks)
        return CanonicalText(text=text, block_starts=starts)


class WebLoaderMethod(enum.StrEnum):
    """How the bytes of a web page were obtained."""

    MANUAL = "manual"
    CRAWL4AI = "crawl4ai"
    JINA = "jina"


class WebFetchConfig(BaseModel):
    """The rules a fetch obeys, injected rather than read from the environment."""

    method: WebLoaderMethod = WebLoaderMethod.MANUAL
    timeout_seconds: float = 15.0
    max_size_mb: int = 10
    max_redirects: int = 5
    jina_api_key: str | None = None
    user_agent: str = "WorkbookLM/0.1 (+https://github.com/workbooklm)"

    @property
    def max_size_bytes(self) -> int:
        return self.max_size_mb * 1024 * 1024


class FetchedPage(BaseModel):
    """What one fetch produced, by whichever method (D25)."""

    url: str
    content: bytes
    content_type: str | None = None
    method: WebLoaderMethod

    @property
    def suffix(self) -> str:
        """The archive's file extension, which is the only thing `load()` needs."""
        return ".html" if (self.content_type or "").endswith("html") else ".md"


_CHUNK_POINT_ID_NAMESPACE = uuid.UUID("8cc2d933-9052-466d-82ea-534d34eead1e")


class Chunk(BaseModel):
    """One chunker output, carrying the provenance a citation and a Qdrant point need."""

    source_id: uuid.UUID
    source_type: Literal["pdf", "web", "text"]
    chunk_index: int
    text: str
    section_path: list[str]
    page_number: int | None = None
    url: str | None = None
    char_start: int | None = None
    char_end: int | None = None

    @property
    def point_id(self) -> uuid.UUID:
        """The deterministic Qdrant point ID (§4.2, D4)."""
        return uuid.uuid5(
            _CHUNK_POINT_ID_NAMESPACE,
            f"{self.source_id}:{self.chunk_index}",
        )


class ChunkConfig(BaseModel):
    """The rules a chunker obeys, injected rather than read from the environment."""

    chunk_size: int = 512
    chunk_overlap: int = 64
    min_chunk_size: int = 50
    tokenizer: str = "cl100k_base"


class SparseVector(BaseModel):
    """A sparse vector: only the non-zero dimensions, as two parallel lists."""

    indices: list[int]
    values: list[float]

    @model_validator(mode="after")
    def validate_parallel(self) -> "SparseVector":
        """The one invariant a sparse vector has."""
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


class ScoredChunk(BaseModel):
    """A chunk plus the score a retriever assigned it."""

    chunk: Chunk
    score: float

    source: Literal['dense', 'sparse', 'rrf', 'rerank', 'graph']

    dense_vector: list[float] | None = Field(default=None, exclude=True, repr=False)


class ChatTurn(BaseModel):
    """One message of a conversation, as the engine sees it."""

    role: Literal["user", "assistant"]
    content: str


class RetrievalConfig(BaseModel):
    """The rules a retriever obeys, injected rather than read from the environment."""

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
        """Validate that the config is internally consistent."""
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
        """Validate that the rerank config is internally consistent."""
        if self.rerank_strategy != "none":
            if self.rerank_top_k <= 0:
                raise ValueError("rerank_top_k must be greater than 0 when rerank is enabled")
            if self.rerank_threshold < 0.0:
                raise ValueError("rerank_threshold must be non-negative when rerank is enabled")
        
        return self

    @model_validator(mode="after")
    def validate_final_top_k(self) -> "RetrievalConfig":
        """Validate that the final_top_k is internally consistent."""
        if self.final_top_k <= 0:
            raise ValueError("final_top_k must be greater than 0")

        if self.final_top_k > self.rerank_top_k and self.rerank_strategy != "none":
            raise ValueError("final_top_k must be less than or equal \
                             to rerank_top_k when rerank is enabled")
        
        return self


class StageTimings(BaseModel):
    """How long each retrieval stage took, in milliseconds (`evaluation.md` §4.4)."""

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
    """The state a retriever returns to the engine, which the engine returns to the caller."""

    original_query: str
    notebook_id: uuid.UUID
    rewritten_query: list[str]
    search_results: list[ScoredChunk]
    reranked_results: list[ScoredChunk]
    final_results: list[ScoredChunk]
    source_ids: list[uuid.UUID] | None
    retrieval_config: RetrievalConfig


class RetrievalResult(BaseModel):
    """The result a retriever returns to the engine, which the engine returns to the caller."""

    chunks: list[ScoredChunk]
    original_query: str
    standalone_query: str
    rewritten_query: list[str]
    config: RetrievalConfig
    timings: StageTimings
    candidate_count: int
    source_ids: list[uuid.UUID] | None = None


class Citation(BaseModel):
    """One claim and the chunks that support it."""

    index: int = Field(ge=1)
    claim: str
    source_chunk_ids: list[uuid.UUID]
    source_ids: list[uuid.UUID]
    confidence: float = 0.0
    verified: bool = False


class CitedAnswer(BaseModel):
    """A finished answer: the text, what justifies it, and what it cost in time."""

    answer_text: str
    citations: list[Citation] = Field(default_factory=list)
    chunks_used: list[ScoredChunk] = Field(default_factory=list)
    model_name: str
    generation_time_ms: int = 0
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
    text: str


class CitationEvent(BaseModel):
    type: Literal["citation"] = "citation"
    citation: Citation
    pending: bool = False


class CitationVerifiedEvent(BaseModel):
    """The same citation again, with `confidence` and `verified` filled in."""

    type: Literal["citation_verified"] = "citation_verified"
    citation: Citation


AnswerStreamEvent = StatusEvent | TokenEvent | CitationEvent | CitationVerifiedEvent


class GenerationConfig(BaseModel):
    """The rules generation obeys, injected rather than read from the environment."""

    max_context_tokens: int = 6000
    tokenizer: str = "cl100k_base"
    history_turns: int = 6
    verify_citations: bool = True
    verification_threshold: float = 0.75
