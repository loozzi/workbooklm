# /src/rag/retrieval/pipeline.py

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
    """Milliseconds since a `time.perf_counter()` reading."""
    return (time.perf_counter() - started) * 1000


class RetrievalPipeline:
    """The retrieval half of the engine, from a question to ranked chunks."""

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
        """Run one retrieval, returning the chunks and how they were produced."""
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

        started = time.perf_counter()
        dense_vectors, sparse_vectors = await self._encode(queries, config)
        timings.embed_ms = _elapsed_ms(started)

        started = time.perf_counter()
        candidates = await self._search(
            notebook_id, dense_vectors, sparse_vectors, config, source_ids
        )
        timings.search_ms = _elapsed_ms(started)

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
        """A config may not name a stage this instance cannot run."""
        if config.sparse_enabled and self._sparse_encoder is None:
            raise ValueError(
                "config.sparse_enabled is True but this pipeline has no SparseEncoder"
            )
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
        """The question to retrieve for: `query` itself, or its standalone form."""
        if not history or config.condense_history_max_tokens <= 0:
            return query

        assert self._condenser is not None
        started = time.perf_counter()
        standalone = await self._condenser.acondense(
            query, history, config.condense_history_max_tokens
        )
        timings.condense_ms = _elapsed_ms(started)
        return standalone or query

    async def _rewrite(
        self,
        query: str,
        config: RetrievalConfig,
        timings: StageTimings,
    ) -> list[str]:
        """The rewrites to search with, always including something to search for."""
        if config.rewrite_strategy == "none" or self._rewriter is None:
            return [query]

        started = time.perf_counter()
        rewrites = await self._rewriter.arewrite(query, config.rewrite_strategy)
        timings.rewrite_ms = _elapsed_ms(started)
        return rewrites or [query]

    async def _encode(
        self,
        queries: list[str],
        config: RetrievalConfig,
    ) -> tuple[list[list[float] | None], list[SparseVector | None]]:
        """One dense and one sparse vector per query, `None` for a disabled leg."""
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
        """Search every encoded query concurrently, merge what comes back."""
        limit = max(
            config.dense_top_k if config.dense_enabled else 0,
            config.sparse_top_k if config.sparse_enabled else 0,
        )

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
        """BM25-encode queries off the event loop."""
        assert self._sparse_encoder is not None
        encoder = self._sparse_encoder
        return await asyncio.to_thread(lambda: [encoder.encode_query(q) for q in queries])

    @staticmethod
    def _merge(results: list[list[ScoredChunk]]) -> list[ScoredChunk]:
        """Collapse per-query result lists into one ranking, best score per chunk."""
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
        """Cross-encoder rerank, or the candidates untouched when it is off."""
        if config.rerank_strategy == "none" or self._reranker is None:
            return candidates

        started = time.perf_counter()
        reranked = await self._reranker.arerank(query, candidates, config.rerank_top_k)
        timings.rerank_ms = _elapsed_ms(started)

        if config.rerank_threshold <= 0.0:
            return reranked
        return [scored for scored in reranked if scored.score >= config.rerank_threshold]
