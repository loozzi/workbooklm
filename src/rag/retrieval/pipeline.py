# /src/rag/retrieval/pipeline.py
"""condense -> rewrite -> search -> fuse -> rerank -> truncate, driven by `RetrievalConfig`.

Async only. A synchronous twin looks harmless and is not: `VectorStore` is an
`AsyncQdrantClient`, so a sync path would need a second client, a second code path
through fusion, and would double every bug found in review. `eval/` and the CLIs
reach this through `asyncio.run`, which costs one line at each call site and keeps
one implementation of the thing whose numbers are supposed to describe production.

Every stage is a config field rather than a constructor flag, because the entire
point of the pipeline is that `eval/` can run the same object twice with two
`RetrievalConfig`s and attribute the difference to exactly one variable
(`evaluation.md` §8.1). A stage that could only be switched at construction time
would make "same engine, different config" false.
"""

import asyncio
import time
import uuid
from collections.abc import Sequence

from rag.retrieval.embeddings import EmbeddingService
from rag.retrieval.query_condenser import QueryCondenserProtocol
from rag.retrieval.query_rewriter import QueryRewriterProtocol
from rag.retrieval.reranker import RerankerProtocol
from rag.retrieval.sparse_encoder import SparseEncoder
from rag.retrieval.vector_store import VectorStore
from rag.schemas import (
    ChatTurn,
    RetrievalConfig,
    RetrievalResult,
    ScoredChunk,
    SparseVector,
    StageTimings,
)


def _elapsed_ms(started: float) -> float:
    """Milliseconds since a `time.perf_counter()` reading.

    `perf_counter`, not `time.time()`: this is a duration, and a wall clock that steps
    backwards mid-request would produce a negative latency in a result file.
    """
    return (time.perf_counter() - started) * 1000


class RetrievalPipeline:
    """The retrieval half of the engine, from a question to ranked chunks.

    Takes loose collaborators rather than Settings, like `EmbeddingService` and
    `VectorStore`: `rag/` never imports `config`, so the eval harness builds one from
    a URL and a model name. Reading settings and passing them in belongs to
    `api/dependencies.py` and `workers/settings.py`.
    """

    def __init__(
        self,
        embedding_service: EmbeddingService,
        vector_store: VectorStore,
        embedding_dimension: int,
        sparse_encoder: SparseEncoder | None = None,
        condenser: QueryCondenserProtocol | None = None,
        rewriter: QueryRewriterProtocol | None = None,
        reranker: RerankerProtocol | None = None,
    ) -> None:
        self._embedding_service = embedding_service
        self._vector_store = vector_store
        # Required, not inferred from the first embedding: `EmbeddingService` verifies
        # every vector against it, and a dimension discovered at runtime would make a
        # misconfigured model look like a working one until the upsert failed.
        self._embedding_dimension = embedding_dimension
        self._sparse_encoder = sparse_encoder
        self._condenser = condenser
        self._rewriter = rewriter
        self._reranker = reranker

    async def aretrieve(
        self,
        notebook_id: object,
        query: str,
        config: RetrievalConfig | None = None,
        history: list[ChatTurn] | None = None,
        source_ids: Sequence[uuid.UUID] | None = None,
    ) -> RetrievalResult:
        """Run one retrieval, returning the chunks and how they were produced.

        Args:
            notebook_id (object): The notebook whose collection is searched.
            query (str): The user's question, verbatim. With history it may be a
                follow-up ("and the second one?"), so rewrites and the reranker work
                from its standalone form: the rewrites are a retrieval device, the
                standalone question is what the user asked, made self-contained.
            config (RetrievalConfig | None): Which stages run. Defaults to
                `RetrievalConfig()`, which is dense + sparse + RRF and therefore needs
                a sparse encoder.
            history (list[ChatTurn] | None): The conversation so far, oldest first,
                excluding `query`. None or empty skips condensing — which is every
                single-turn eval run, so their numbers do not move.
            source_ids (Sequence[uuid.UUID] | None): Restrict retrieval to these
                sources of the notebook. `None` searches all of them. Passed to
                `VectorStore.search`, which filters inside Qdrant on every leg, so
                `dense_top_k` / `sparse_top_k` still count only selected sources.
                An empty sequence selects nothing and returns no chunks without
                running any stage (see below).

        Returns:
            RetrievalResult: The ranked chunks plus the config, rewrites and timings
                that produced them — everything `eval/` needs to write one result row
                (`evaluation.md` §8.2) without asking the pipeline a second question.

        Raises:
            ValueError: If the config asks for a stage this pipeline has no
                collaborator for. Raised before any network call, because the
                alternative — a sparse leg silently skipped — produces a plausible
                number that is not the number the config names.
        """
        config = config or RetrievalConfig()
        self._check_wiring(config, history)

        timings = StageTimings()

        if source_ids is not None and not source_ids:
            return RetrievalResult(
                chunks=[],
                original_query=query,
                standalone_query=query,
                rewritten_query=[],
                config=config,
                timings=timings,
                candidate_count=0,
                source_ids=[],
            )

        standalone_query = await self._condense(query, history, config, timings)
        queries = await self._rewrite(standalone_query, config, timings)

        # No condition around these two: encoding and search are the stages that
        # always run, which is why they are timed here rather than inside the helper
        # like the optional ones.
        started = time.perf_counter()
        dense_vectors, sparse_vectors = await self._encode(queries, config)
        timings.embed_ms = _elapsed_ms(started)

        started = time.perf_counter()
        candidates = await self._search(
            notebook_id, dense_vectors, sparse_vectors, config, source_ids
        )
        timings.search_ms = _elapsed_ms(started)

        # Before reranking and the final cut, per `RetrievalResult.candidate_count`:
        # the gap between this and `len(chunks)` is what the reranker threw away, and
        # it is the number that says whether `rerank_top_k` is starving generation.
        candidate_count = len(candidates)

        chunks = await self._rerank(standalone_query, candidates, config, timings)

        return RetrievalResult(
            chunks=chunks[: config.final_top_k],
            original_query=query,
            standalone_query=standalone_query,
            rewritten_query=queries,
            config=config,
            timings=timings,
            candidate_count=candidate_count,
            source_ids=list(source_ids) if source_ids is not None else None,
        )

    def _check_wiring(self, config: RetrievalConfig, history: list[ChatTurn] | None) -> None:
        """A config may not name a stage this instance cannot run.

        `RetrievalConfig`'s own validators check that the config is internally
        consistent; they cannot know whether *this* pipeline was given a sparse
        encoder. That is the check here, and it belongs before the first await so the
        failure names the missing collaborator instead of surfacing later as a
        `TypeError` inside a zip.
        """
        if config.sparse_enabled and self._sparse_encoder is None:
            raise ValueError(
                "config.sparse_enabled is True but this pipeline has no SparseEncoder"
            )
        # Only when history is actually passed: an eval pipeline has no condenser and
        # runs single-turn, and the default budget must not make it unusable.
        if history and config.condense_history_max_tokens > 0 and self._condenser is None:
            raise ValueError(
                "history was passed and condensing is on "
                f"(condense_history_max_tokens={config.condense_history_max_tokens}) "
                "but this pipeline has no query condenser"
            )
        if config.rewrite_strategy != "none" and self._rewriter is None:
            raise ValueError(
                f"config.rewrite_strategy is {config.rewrite_strategy!r} "
                "but this pipeline has no query rewriter"
            )
        if config.rerank_strategy != "none" and self._reranker is None:
            raise ValueError(
                f"config.rerank_strategy is {config.rerank_strategy!r} "
                "but this pipeline has no reranker"
            )

    async def _condense(
        self,
        query: str,
        history: list[ChatTurn] | None,
        config: RetrievalConfig,
        timings: StageTimings,
    ) -> str:
        """The question to retrieve for: `query` itself, or its standalone form.

        Skipped — and left at 0.0 ms, like any stage that did not run — when there is
        no history or the budget is zero. With history present the call is always
        made: only a model can tell a follow-up from a self-contained question, and
        the prompt hands a self-contained one back unchanged.
        """
        if not history or config.condense_history_max_tokens <= 0:
            return query

        assert self._condenser is not None  # guaranteed by _check_wiring
        started = time.perf_counter()
        standalone = await self._condenser.acondense(
            query, history, config.condense_history_max_tokens
        )
        timings.condense_ms = _elapsed_ms(started)
        # A condenser that returns nothing must not turn into a search for nothing.
        return standalone or query

    async def _rewrite(
        self,
        query: str,
        config: RetrievalConfig,
        timings: StageTimings,
    ) -> list[str]:
        """The rewrites to search with, always including something to search for.

        Returns a single-element list when rewriting is off, so the search stage has
        one shape to handle rather than two.

        Times itself rather than being timed by the caller, so that a stage which did
        not run reports 0.0 instead of the microsecond it took to decide not to. The
        difference matters at a glance in a result file: 0.0 reads as "off", 0.001
        reads as "on and suspiciously fast".
        """
        if config.rewrite_strategy == "none" or self._rewriter is None:
            return [query]

        started = time.perf_counter()
        rewrites = await self._rewriter.arewrite(query, config.rewrite_strategy)
        timings.rewrite_ms = _elapsed_ms(started)
        # A rewriter that returns nothing must not turn into a search for nothing.
        return rewrites or [query]

    async def _encode(
        self,
        queries: list[str],
        config: RetrievalConfig,
    ) -> tuple[list[list[float] | None], list[SparseVector | None]]:
        """One dense and one sparse vector per query, `None` for a disabled leg.

        Apart from `_search` so the two can be timed apart (`StageTimings.embed_ms`):
        with a hosted embedder this is a network round trip of its own, and folded
        into the search it read as a slow Qdrant.
        """
        dense_vectors: list[list[float] | None] = [None] * len(queries)
        if config.dense_enabled:
            dense_vectors = list(
                await self._embedding_service.abatch_embed(
                    queries, dimension=self._embedding_dimension
                )
            )

        sparse_vectors: list[SparseVector | None] = [None] * len(queries)
        if config.sparse_enabled:
            sparse_vectors = list(await self._encode_queries(queries))
        return dense_vectors, sparse_vectors

    async def _search(
        self,
        notebook_id: object,
        dense_vectors: list[list[float] | None],
        sparse_vectors: list[SparseVector | None],
        config: RetrievalConfig,
        source_ids: Sequence[uuid.UUID] | None,
    ) -> list[ScoredChunk]:
        """Search every encoded query concurrently, merge what comes back.

        `source_ids` goes to the store as-is and nothing here filters the results: the
        scope is applied inside Qdrant, and a second filter in Python would only hide
        a store that stopped applying it.
        """
        # One `limit` reaches the store, which spends `LIMIT_FACTOR * limit` per leg
        # internally when fusing. Taking the max rather than the sum: with RRF the two
        # legs are fused into one ranked list, so `dense_top_k` and `sparse_top_k`
        # describe how deep each leg reaches, not two quotas to be added up.
        limit = max(
            config.dense_top_k if config.dense_enabled else 0,
            config.sparse_top_k if config.sparse_enabled else 0,
        )

        # Concurrently, not in sequence: with three rewrites this is three round trips
        # to the same Qdrant, and awaiting them one by one triples the stage's latency
        # for no reason other than the shape of the loop.
        results = await asyncio.gather(
            *(
                self._vector_store.search(
                    notebook_id=notebook_id,
                    query_vector=dense_vector,
                    query_sparse_vector=sparse_vector,
                    limit=limit,
                    source_ids=source_ids,
                )
                for dense_vector, sparse_vector in zip(
                    dense_vectors, sparse_vectors, strict=True
                )
            )
        )
        return self._merge(results)

    async def _encode_queries(self, queries: list[str]) -> list[SparseVector]:
        """BM25-encode queries off the event loop.

        `encode_query`, never `encode_documents`: a document vector carries term
        frequency while a query vector only marks which terms are present, and under
        `Modifier.IDF` the query-side weighting is the IDF Qdrant multiplies in. Using
        the document encoder here raises nothing and skews every score — see
        `SparseEncoder.encode_query`.

        `to_thread` for the same reason `IngestionService._encode_sparse` uses it: the
        encoder is synchronous and CPU-bound, so calling it inline stalls every other
        task on this loop, including the embedding call that should be overlapping it.
        """
        assert self._sparse_encoder is not None  # guaranteed by _check_wiring
        encoder = self._sparse_encoder
        return await asyncio.to_thread(lambda: [encoder.encode_query(q) for q in queries])

    @staticmethod
    def _merge(results: list[list[ScoredChunk]]) -> list[ScoredChunk]:
        """Collapse per-query result lists into one ranking, best score per chunk.

        Deduplication is by `point_id`, the deterministic chunk id (D4), so the same
        chunk found by two rewrites counts once. Without this, `final_top_k` fills up
        with three copies of one chunk and generation receives a third of the evidence
        the config asked for — a failure that reads as bad retrieval rather than as a
        missing dict.

        Max score rather than a cross-query RRF: within one call every score comes
        from the same scoring function (the store already fused the legs), so the
        maximum is meaningful and needs no new constant. A second RRF across rewrites
        is a real option, but it is a change to measure against this one, not a
        default to assume.
        """
        best: dict[object, ScoredChunk] = {}
        for scored in (item for result in results for item in result):
            point_id = scored.chunk.point_id
            current = best.get(point_id)
            if current is None or scored.score > current.score:
                best[point_id] = scored
        return sorted(best.values(), key=lambda scored: scored.score, reverse=True)

    async def _rerank(
        self,
        query: str,
        candidates: list[ScoredChunk],
        config: RetrievalConfig,
        timings: StageTimings,
    ) -> list[ScoredChunk]:
        """Cross-encoder rerank, or the candidates untouched when it is off.

        The threshold is applied here rather than inside the reranker because it is a
        property of the config, not of the model, and `rerank_threshold` is only
        comparable to a rerank score — applying it to a cosine or BM25 score, which is
        what filtering unreranked candidates would do, compares two different scales.
        """
        if config.rerank_strategy == "none" or self._reranker is None:
            return candidates

        started = time.perf_counter()
        reranked = await self._reranker.arerank(query, candidates, config.rerank_top_k)
        timings.rerank_ms = _elapsed_ms(started)

        if config.rerank_threshold <= 0.0:
            return reranked
        return [scored for scored in reranked if scored.score >= config.rerank_threshold]
