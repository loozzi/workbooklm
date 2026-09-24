# /src/services/rag_answers.py
"""The answer engine that actually calls a model: retrieval, then generation.

This is the seam `PlaceholderAnswerEngine` was holding open (D35). It is the entry
point in the `rag/` sense — the one place that reads `Settings`, builds the
collaborators the engine needs and maps configuration onto the plain Pydantic
objects `rag/` trades in. `rag/` itself reads no environment (enforced constraint 2),
so this mapping is deliberately duplicated here rather than pushed inward; it is the
same mapping `workers/settings.py` does for ingestion, and the one `eval/` copies to
prove its numbers describe production.

**Why the LLM client is built per answer and the chat model is not.** The chat model
owns an HTTP connection pool and is expensive to construct, so it is built once at
startup and shared. `LLMClient` is the opposite: it carries the notebook id and the
usage sink for *this* answer, and is cheap (§8.3). One long-lived model, one wrapper
per run — and because condenser, rewriter and generation all take that same wrapper,
every provider call an answer makes lands in one sink under one notebook id.

Embeddings follow the same recipe: the `EmbeddingService` is long-lived and shared,
and each answer wraps it in a `MeteredEmbeddingService` carrying the answer's sink —
one for retrieval (`embed_query`) and one for the citation verifier (`embed_verify`).
"""

import time
import uuid
from collections.abc import AsyncIterator, Sequence

import structlog
from langchain_core.language_models.chat_models import BaseChatModel
from openinference.semconv.trace import (
    DocumentAttributes,
    OpenInferenceSpanKindValues,
    SpanAttributes,
)

from common.tracing import operation_span
from config import Settings
from rag.generation.service import GenerationService
from rag.generation.suggester import LLMQuestionSuggester
from rag.generation.titler import LLMSessionTitler
from rag.generation.verifier import CitationVerifier
from rag.retrieval.embeddings import EmbeddingService
from rag.retrieval.pipeline import RetrievalPipeline
from rag.retrieval.query_condenser import LLMQueryCondenser
from rag.retrieval.query_rewriter import LLMQueryRewriter
from rag.retrieval.sparse_encoder import SparseEncoder
from rag.retrieval.vector_store import VectorStore
from rag.schemas import (
    AnswerStreamEvent,
    ChatTurn,
    Citation,
    CitationEvent,
    CitationVerifiedEvent,
    GenerationConfig,
    RetrievalConfig,
    RetrievalResult,
    StatusEvent,
    StatusStage,
    TokenEvent,
)
from services.answer_timings import AnswerTimings, elapsed_ms
from services.chat_answers import AnswerRun
from services.chat_stream import (
    EVENT_CITATION,
    EVENT_CITATION_VERIFIED,
    EVENT_STATUS,
    EVENT_TOKEN,
)
from services.llm.client import LLMClient
from services.llm.embeddings import MeteredEmbeddingService
from services.llm.schemas import Operation
from services.llm.usage import ListUsageSink, UsageSink

log = structlog.get_logger(__name__)


def retrieval_config(settings: Settings) -> RetrievalConfig:
    """`InferenceSettings` -> what the pipeline obeys. Field for field, no cleverness.

    Written out rather than `RetrievalConfig(**settings.inference.model_dump())`: the
    two models share most field names today and must not be coupled by that
    coincidence. A generation field added to `InferenceSettings` would otherwise
    arrive here as a `ValidationError` at boot.
    """
    inference = settings.inference
    return RetrievalConfig(
        condense_history_max_tokens=inference.condense_history_max_tokens,
        rewrite_strategy=inference.rewrite_strategy,
        multi_query_count=inference.multi_query_count,
        dense_enabled=inference.dense_enabled,
        dense_top_k=inference.dense_top_k,
        sparse_enabled=inference.sparse_enabled,
        sparse_top_k=inference.sparse_top_k,
        fusion_strategy=inference.fusion_strategy,
        rrf_k=inference.rrf_k,
        rerank_strategy=inference.rerank_strategy,
        rerank_top_k=inference.rerank_top_k,
        rerank_threshold=inference.rerank_threshold,
        final_top_k=inference.final_top_k,
    )


def generation_config(settings: Settings) -> GenerationConfig:
    """`InferenceSettings` -> what generation obeys. The other half of the mapping."""
    inference = settings.inference
    return GenerationConfig(
        max_context_tokens=inference.max_context_tokens,
        tokenizer=inference.tokenizer,
        history_turns=inference.history_turns,
        verify_citations=inference.verify_citations,
        verification_threshold=inference.verification_threshold,
    )


class RagAnswerEngine:
    """Retrieval + generation behind the `AnswerEngineProtocol` the gateway reads.

    Holds only long-lived collaborators. Everything per-answer — the LLM client, the
    metered embedders, the pipeline, the verifier, the generation service — is built
    inside `answer`, which costs a few object allocations and buys the property that
    two concurrent answers in two notebooks never share a usage sink or a notebook id.
    """

    def __init__(
        self,
        *,
        settings: Settings,
        chat_model: BaseChatModel,
        embedding_service: EmbeddingService,
        vector_store: VectorStore,
        sparse_encoder: SparseEncoder | None = None,
        verification_embedding_service: EmbeddingService | None = None,
    ) -> None:
        """
        Args:
            verification_embedding_service: What the citation verifier embeds with;
                defaults to `embedding_service`. It must be the same model — it
                exists only so the entry point can hand in a differently *named*
                wrapper, and a trace can tell the verifier's embedding calls from
                retrieval's (`TracedEmbeddingService`).
        """
        self._settings = settings
        self._chat_model = chat_model
        self._embedding_service = embedding_service
        self._verification_embedding_service = (
            verification_embedding_service or embedding_service
        )
        self._vector_store = vector_store
        self._sparse_encoder = sparse_encoder
        self._retrieval_config = retrieval_config(settings)
        self._generation_config = generation_config(settings)
        if self._retrieval_config.sparse_enabled and sparse_encoder is None:
            # The pipeline would raise this on the first question instead, which is
            # a 500 per user rather than one line at startup.
            log.warning(
                "answer_engine.sparse_without_encoder",
                detail="inference.sparse_enabled is on but no SparseEncoder was built",
            )

    async def answer(
        self,
        question: str,
        *,
        notebook_id: uuid.UUID | None = None,
        history: Sequence[ChatTurn] = (),
        source_ids: Sequence[uuid.UUID] | None = None,
        run: AnswerRun | None = None,
        **_: object,
    ) -> AsyncIterator[tuple[str, dict]]:
        """One answer as wire events: `status`, `token`s, then a `citation` per marker.

        No `done` and no `error`. `done` needs the persisted message id and belongs
        to `build_producer`; an exception raised here becomes `error` in `ChatRunner`,
        which is the one place that guarantees a thread ends exactly once.
        """
        if notebook_id is None:
            raise ValueError("RagAnswerEngine.answer requires a notebook_id")

        usage = run.usage if run is not None else None
        llm = self._client(notebook_id, usage)
        turns = list(history)
        # Into the run's when there is one, so the producer can log it; a throwaway
        # otherwise, so the timing code below has one shape either way.
        timings = run.timings if run is not None else AnswerTimings()

        yield EVENT_STATUS, {"stage": "retrieving"}
        started = time.perf_counter()
        result = await self._retrieve(
            llm,
            self._embedder(self._embedding_service, "embed_query", notebook_id, usage),
            notebook_id,
            question,
            turns,
            source_ids,
        )
        timings.record_retrieval(result.timings, elapsed_ms(started))
        if run is not None:
            run.retrieved_chunks = _snapshot(result)
            run.passages = [scored.chunk.text for scored in result.chunks]

        # Per answer rather than once at startup, as it used to be: the verifier's
        # embeddings are part of this answer's bill, so it must hold this answer's
        # sink. Construction is two assignments; nothing is lost by rebuilding it.
        verifier = CitationVerifier(
            self._embedder(
                self._verification_embedding_service, "embed_verify", notebook_id, usage
            ),
            embedding_dimension=self._settings.embedding.dimensions,
            similarity_threshold=self._settings.inference.verification_threshold,
        )
        generation = GenerationService(llm, verifier, self._generation_config)
        async for event in _timed_generation(
            generation.astream_answer(question, result.chunks, turns), timings
        ):
            yield _to_wire(event)

    async def title(
        self,
        question: str,
        *,
        notebook_id: uuid.UUID | None = None,
        usage: UsageSink | None = None,
    ) -> str:
        """A session title from its first question — `SessionTitlerProtocol`.

        On the engine because the engine already owns the one chat model and the
        per-call `LLMClient` recipe; a separate titler class would hold the same two
        things. Its own client, since it runs as its own task beside the answer, but
        the caller's sink: the title call is part of the same answer's bill.
        """
        return await LLMSessionTitler(self._client(notebook_id, usage)).atitle(question)

    async def suggest_followups(
        self,
        question: str,
        answer: str,
        passages: Sequence[str],
        *,
        notebook_id: uuid.UUID | None = None,
        usage: UsageSink | None = None,
    ) -> list[str]:
        """Questions to ask after `answer` — `FollowupSuggesterProtocol`.

        On the engine for the reason `title` is: it owns the chat model and the
        per-call client recipe. The caller's sink, so the chips are on the answer's bill.
        """
        return await LLMQuestionSuggester(self._client(notebook_id, usage)).afollowups(
            question, answer, passages, count=self._settings.suggestions.followup_count
        )

    def _client(self, notebook_id: uuid.UUID | None, usage: UsageSink | None) -> LLMClient:
        """One wrapper per call site, recording into the caller's sink when it gave one.

        A throwaway sink otherwise (eval and tests call the engine without a run),
        so the usage is still priced and logged — just not persisted.
        """
        return LLMClient(
            model=self._chat_model,
            provider=self._settings.llm.provider,
            model_name=self._settings.llm.model,
            sink=usage if usage is not None else ListUsageSink(),
            notebook_id=notebook_id,
        )

    def _embedder(
        self,
        inner: EmbeddingService,
        operation: Operation,
        notebook_id: uuid.UUID | None,
        usage: UsageSink | None,
    ) -> EmbeddingService:
        """The shared embedding service, metered into this answer's sink.

        Wraps whatever the entry point handed in — in production that is a
        `TracedEmbeddingService`, so the span and the ledger row describe the same
        call. A throwaway sink when the caller gave none, as `_client` does.
        """
        return MeteredEmbeddingService(
            inner,
            operation=operation,
            provider=self._settings.embedding.provider,
            model_name=self._settings.embedding.model,
            sink=usage if usage is not None else ListUsageSink(),
            notebook_id=notebook_id,
        )

    async def _retrieve(
        self,
        llm: LLMClient,
        embedding_service: EmbeddingService,
        notebook_id: uuid.UUID,
        question: str,
        history: list[ChatTurn],
        source_ids: Sequence[uuid.UUID] | None,
    ) -> RetrievalResult:
        pipeline = RetrievalPipeline(
            embedding_service=embedding_service,
            vector_store=self._vector_store,
            embedding_dimension=self._settings.embedding.dimensions,
            sparse_encoder=self._sparse_encoder,
            condenser=LLMQueryCondenser(llm),
            rewriter=LLMQueryRewriter(llm, self._retrieval_config.multi_query_count),
            # No reranker is implemented yet. `RetrievalConfig.rerank_strategy`
            # defaults to "none", and setting it to anything else fails loudly in
            # `_check_wiring` rather than silently skipping the stage.
            reranker=None,
        )
        # The span belongs here and not in `RetrievalPipeline`, because `rag/` imports
        # nothing from this project and `common/tracing.py` reads `Settings`. That is
        # not a workaround: `aretrieve` already returns a `RetrievalResult` describing
        # everything it did — the queries, the counts, the per-stage timings — for
        # exactly this kind of caller-side reporting, so the engine stays unaware it
        # is observed and the trace still shows the whole stage.
        #
        # Without it, retrieval is the one step of an answer that is invisible in
        # Phoenix: embeddings do not go through LangChain's callback manager and the
        # Qdrant client is not instrumented at all, so "search returned nothing" —
        # the single most common reason for a wrong answer — looked identical to
        # "the model chose not to answer".
        with operation_span(
            "retrieve",
            kind=OpenInferenceSpanKindValues.RETRIEVER,
            **{SpanAttributes.INPUT_VALUE: question},
        ) as span:
            result = await pipeline.aretrieve(
                notebook_id,
                question,
                config=self._retrieval_config,
                history=history,
                source_ids=source_ids,
            )
            span.set(**_retrieval_attributes(result))
        return result


async def _timed_generation(
    events: AsyncIterator[AnswerStreamEvent], timings: AnswerTimings
) -> AsyncIterator[AnswerStreamEvent]:
    """Pass generation's events through, reading its stage boundaries off them.

    Timed here, from the events, rather than inside `GenerationService`: the events
    already mark every boundary the budget needs — the first token, the text being
    final, the last score — so `rag/` stays unaware it is measured, exactly as it
    is unaware it is traced.

    The clock keeps running while the consumer holds a yielded event (the producer
    writes the answer to Postgres on `status: verifying` before asking for the next
    one), so `verify_ms` is when the last score *reached the run*, which is what a
    user waits for — not the verifier's own compute time.
    """
    started = time.perf_counter()
    text_final: float | None = None
    verifying_since: float | None = None
    async for event in events:
        if isinstance(event, TokenEvent):
            if timings.first_token_ms is None:
                timings.first_token_ms = elapsed_ms(started)
        elif text_final is None and (
            isinstance(event, CitationEvent)
            or (isinstance(event, StatusEvent) and event.stage == StatusStage.VERIFYING)
        ):
            # The first non-token event after the stream: the text cannot change.
            text_final = time.perf_counter()
            timings.generate_ms = elapsed_ms(started)
        if (
            verifying_since is None
            and isinstance(event, StatusEvent)
            and event.stage == StatusStage.VERIFYING
        ):
            verifying_since = time.perf_counter()
        yield event
    if text_final is None:
        timings.generate_ms = elapsed_ms(started)
    if verifying_since is not None:
        timings.verify_ms = elapsed_ms(verifying_since)


def _to_wire(event: AnswerStreamEvent) -> tuple[str, dict]:
    """A `rag/` event as the (name, payload) pair the stream publishes (§7.2).

    The translation happens here, at the boundary, rather than inside `rag/`: the
    engine must not know that its output becomes SSE, and the wire contract must not
    be changeable by an edit inside the engine.
    """
    match event:
        case StatusEvent():
            return EVENT_STATUS, {"stage": event.stage.value}
        case TokenEvent():
            return EVENT_TOKEN, {"text": event.text}
        case CitationEvent():
            return EVENT_CITATION, _citation_payload(event.citation, pending=event.pending)
        case CitationVerifiedEvent():
            return EVENT_CITATION_VERIFIED, _citation_payload(event.citation, pending=False)
    raise TypeError(f"unhandled answer event: {type(event).__name__}")


def _citation_payload(citation: Citation, *, pending: bool) -> dict:
    """One shape for `citation` and `citation_verified`: a client replaces by `index`."""
    return {
        "index": citation.index,
        "claim": citation.claim,
        "source_chunk_ids": [str(chunk_id) for chunk_id in citation.source_chunk_ids],
        # Parallel to source_chunk_ids — chunk i came from source i. The singular
        # `source_id` stays for the documented contract and for a client that only
        # wants somewhere to link to.
        "source_ids": [str(source_id) for source_id in citation.source_ids],
        "source_id": str(citation.source_ids[0]) if citation.source_ids else None,
        "confidence": citation.confidence,
        "verified": citation.verified,
        # True until this citation's `citation_verified` arrives: `verified: false`
        # then means "not scored yet", not "below the threshold".
        "pending": pending,
    }


def _snapshot(result: RetrievalResult) -> list[dict]:
    """What retrieval returned, as the JSON a human reads when an answer looks wrong.

    `chat_messages.retrieved_chunks_json` is a diagnostic, never queried (D34), so it
    holds the identifiers and the scores rather than the chunk text: the text is in
    Qdrant under exactly these ids, and copying it into every transcript row would
    multiply the size of the table by the size of the corpus.
    """
    return [
        {
            "chunk_id": str(scored.chunk.point_id),
            "source_id": str(scored.chunk.source_id),
            "chunk_index": scored.chunk.chunk_index,
            "score": scored.score,
            "retriever": scored.source,
        }
        for scored in result.chunks
    ]


def _retrieval_attributes(result: RetrievalResult) -> dict:
    """What a retrieval span reports: the documents, and the numbers around them.

    The documents go in under OpenInference's convention rather than as a blob,
    which is what makes Phoenix render them as a ranked, scored list instead of one
    unreadable attribute — the view that answers "did it find the right passages?"
    at a glance.

    `chunk_count` is the number this whole span exists for. Zero means the answer
    that follows is an abstention, and it separates the two failures that otherwise
    look identical from the outside: nothing was found, versus something was found
    and the model still would not use it.
    """
    attributes: dict = {
        "workbooklm.retrieval.chunk_count": len(result.chunks),
        # The gap between this and chunk_count is what reranking and final_top_k
        # discarded; equal numbers with a zero count means the search itself found
        # nothing, which is a different problem from cutting too aggressively.
        "workbooklm.retrieval.candidate_count": result.candidate_count,
        "workbooklm.retrieval.standalone_query": result.standalone_query,
        "workbooklm.retrieval.rewrite_count": len(result.rewritten_query),
        "workbooklm.retrieval.condense_ms": result.timings.condense_ms,
        "workbooklm.retrieval.rewrite_ms": result.timings.rewrite_ms,
        "workbooklm.retrieval.embed_ms": result.timings.embed_ms,
        "workbooklm.retrieval.search_ms": result.timings.search_ms,
        "workbooklm.retrieval.rerank_ms": result.timings.rerank_ms,
    }
    for position, scored in enumerate(result.chunks):
        prefix = f"{SpanAttributes.RETRIEVAL_DOCUMENTS}.{position}."
        attributes[f"{prefix}{DocumentAttributes.DOCUMENT_ID}"] = str(scored.chunk.point_id)
        attributes[f"{prefix}{DocumentAttributes.DOCUMENT_CONTENT}"] = scored.chunk.text
        attributes[f"{prefix}{DocumentAttributes.DOCUMENT_SCORE}"] = scored.score
    return attributes
