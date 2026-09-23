# /tests/unit/rag/test_retrieval_pipeline.py
"""What `RetrievalPipeline` does with a config, against fakes for every collaborator.

Every stage here is optional, so most of what can go wrong is a stage that silently
does not run, or one that runs with the wrong input — a query encoded as a document,
duplicate chunks filling `final_top_k`, a missing reranker swallowing the results.
None of those raise in production, so they are pinned here instead.

Protocols in this codebase are structural (`typing.Protocol`), so these fakes are the
real interface check: if a signature drifts, these calls stop matching.
"""

import asyncio
import uuid

import pytest

from rag.retrieval.pipeline import RetrievalPipeline
from rag.schemas import ChatTurn, Chunk, RetrievalConfig, ScoredChunk, SparseVector

DIMENSION = 2


def chunk(index: int) -> Chunk:
    # A fixed source_id so `point_id` is a function of chunk_index alone, which is what
    # makes "the same chunk from two rewrites" expressible in a test.
    return Chunk(
        source_id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
        source_type="text",
        chunk_index=index,
        text=f"chunk {index}",
        section_path=[],
    )


def scored(index: int, score: float, source: str = "dense") -> ScoredChunk:
    return ScoredChunk(chunk=chunk(index), score=score, source=source)


class FakeEmbeddingService:
    def __init__(self) -> None:
        self.batches: list[list[str]] = []

    async def abatch_embed(self, texts: list[str], dimension: int) -> list[list[float]]:
        assert dimension == DIMENSION
        self.batches.append(texts)
        return [[0.1, 0.2] for _ in texts]


class FakeSparseEncoder:
    def __init__(self) -> None:
        self.queries: list[str] = []
        self.documents: list[list[str]] = []

    def encode_query(self, text: str) -> SparseVector:
        self.queries.append(text)
        return SparseVector(indices=[1], values=[1.0])

    def encode_documents(self, texts: list[str]) -> list[SparseVector]:
        # Recorded rather than raising, so the test that catches this failure reports
        # "the document encoder was used" instead of an unrelated stack trace.
        self.documents.append(texts)
        return [SparseVector(indices=[1], values=[3.0]) for _ in texts]


class FakeVectorStore:
    def __init__(self, results: list[list[ScoredChunk]] | None = None) -> None:
        self.calls: list[dict] = []
        self._results = results

    async def search(self, **kwargs) -> list[ScoredChunk]:
        self.calls.append(kwargs)
        if self._results is None:
            return [scored(0, 0.9), scored(1, 0.8)]
        return self._results[len(self.calls) - 1]


class FakeCondenser:
    def __init__(self, standalone: str) -> None:
        self._standalone = standalone
        self.calls: list[tuple[str, list[ChatTurn], int]] = []

    async def acondense(
        self, query: str, history: list[ChatTurn], max_history_tokens: int
    ) -> str:
        self.calls.append((query, history, max_history_tokens))
        return self._standalone


class FakeRewriter:
    def __init__(self, rewrites: list[str]) -> None:
        self._rewrites = rewrites
        self.calls: list[tuple[str, str]] = []

    async def arewrite(self, query: str, strategy: str) -> list[str]:
        self.calls.append((query, strategy))
        return self._rewrites


class FakeReranker:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int, int]] = []

    async def arerank(
        self, query: str, results: list[ScoredChunk], top_k: int
    ) -> list[ScoredChunk]:
        self.calls.append((query, len(results), top_k))
        return [
            ScoredChunk(chunk=item.chunk, score=score, source="rerank")
            for item, score in zip(results[:top_k], [0.9, 0.1], strict=False)
        ]


def build(**overrides) -> tuple[RetrievalPipeline, dict]:
    parts = {
        "embedding_service": FakeEmbeddingService(),
        "vector_store": FakeVectorStore(),
        "embedding_dimension": DIMENSION,
        "sparse_encoder": FakeSparseEncoder(),
        "condenser": None,
        "rewriter": None,
        "reranker": None,
    }
    parts.update(overrides)
    return RetrievalPipeline(**parts), parts


SPARSE_ONLY = RetrievalConfig(
    rewrite_strategy="none",
    dense_enabled=False,
    sparse_enabled=True,
    fusion_strategy="none",
    rerank_strategy="none",
    sparse_top_k=10,
    final_top_k=10,
)

DENSE_ONLY = SPARSE_ONLY.model_copy(update={"dense_enabled": True, "sparse_enabled": False})


async def test_sparse_only_runs_with_no_reranker_and_no_embedding_call():
    """The config the sparse task is measured on, and the regression for a real bug:
    `results` was previously assigned only inside `if reranker:`, so the default path
    raised UnboundLocalError and threw the retrieved chunks away."""
    pipeline, parts = build()

    result = await pipeline.aretrieve(uuid.uuid4(), "cache miss", config=SPARSE_ONLY)

    assert [item.chunk.chunk_index for item in result.chunks] == [0, 1]
    # Sparse-only spends no embedding call at all, which is what makes it the cheap,
    # deterministic config to debug the harness with.
    assert parts["embedding_service"].batches == []
    (call,) = parts["vector_store"].calls
    assert call["query_vector"] is None
    assert call["query_sparse_vector"].indices == [1]


async def test_a_query_is_encoded_with_the_query_encoder():
    """The easiest thing in the feature to get wrong, and it raises nothing: a document
    vector carries term frequency, a query vector only marks which terms are present."""
    pipeline, parts = build()

    await pipeline.aretrieve(uuid.uuid4(), "cache miss", config=SPARSE_ONLY)

    encoder = parts["sparse_encoder"]
    assert encoder.queries == ["cache miss"]
    assert encoder.documents == []


async def test_dense_only_passes_the_dimension_and_no_sparse_vector():
    pipeline, parts = build()

    await pipeline.aretrieve(uuid.uuid4(), "cache miss", config=DENSE_ONLY)

    assert parts["embedding_service"].batches == [["cache miss"]]
    (call,) = parts["vector_store"].calls
    assert call["query_sparse_vector"] is None
    assert call["query_vector"] == [0.1, 0.2]


async def test_rewrites_search_concurrently_and_merge_to_one_chunk_per_point():
    """Three rewrites finding the same chunk must not fill final_top_k with copies of it."""
    store = FakeVectorStore(
        results=[
            [scored(0, 0.5), scored(1, 0.4)],
            [scored(0, 0.9)],
            [scored(2, 0.2)],
        ]
    )
    pipeline, _ = build(
        vector_store=store,
        rewriter=FakeRewriter(["q1", "q2", "q3"]),
    )
    config = SPARSE_ONLY.model_copy(update={"rewrite_strategy": "multi-query"}) 

    result = await pipeline.aretrieve(uuid.uuid4(), "original", config=config)

    assert len(store.calls) == 3
    assert result.rewritten_query == ["q1", "q2", "q3"]
    # Chunk 0 was found twice; it appears once, carrying the better of the two scores.
    assert [item.chunk.chunk_index for item in result.chunks] == [0, 1, 2]
    assert result.chunks[0].score == 0.9
    assert result.candidate_count == 3


async def test_rerank_receives_the_original_query_and_the_config_top_k():
    """The rewrites are a retrieval device; what the user asked is what gets scored."""
    reranker = FakeReranker()
    pipeline, _ = build(rewriter=FakeRewriter(["rewritten"]), reranker=reranker)
    config = SPARSE_ONLY.model_copy(
        update={
            "rewrite_strategy": "multi-query",
            "rerank_strategy": "bge",
            "rerank_top_k": 2,
            "final_top_k": 1,
        }
    )

    result = await pipeline.aretrieve(uuid.uuid4(), "original", config=config)

    assert reranker.calls == [("original", 2, 2)]
    # candidate_count is measured before reranking and truncation, so the gap between
    # it and len(chunks) is what those two stages dropped.
    assert result.candidate_count == 2
    assert len(result.chunks) == 1


async def test_rerank_threshold_filters_on_the_rerank_score_only():
    pipeline, _ = build(reranker=FakeReranker())
    config = SPARSE_ONLY.model_copy(
        update={
            "rerank_strategy": "bge",
            "rerank_top_k": 2,
            "rerank_threshold": 0.5,
            "final_top_k": 2,
        }
    )

    result = await pipeline.aretrieve(uuid.uuid4(), "cache miss", config=config)

    # The fake scores the second candidate 0.1; only the 0.9 survives the threshold.
    assert [item.score for item in result.chunks] == [0.9]


async def test_timings_are_recorded_in_milliseconds():
    pipeline, _ = build()

    result = await pipeline.aretrieve(uuid.uuid4(), "cache miss", config=SPARSE_ONLY)

    assert result.timings.search_ms > 0
    # Stages that did not run stay at zero rather than being absent.
    assert result.timings.rerank_ms == 0.0
    assert result.timings.total_ms >= result.timings.search_ms


class SlowEmbeddingService(FakeEmbeddingService):
    async def abatch_embed(self, texts: list[str], dimension: int) -> list[list[float]]:
        await asyncio.sleep(0.05)
        return await super().abatch_embed(texts, dimension)


async def test_query_embedding_is_timed_apart_from_the_qdrant_search():
    """A slow hosted embedder must show up as embed_ms, not as a slow Qdrant."""
    pipeline, _ = build(embedding_service=SlowEmbeddingService())
    result = await pipeline.aretrieve(uuid.uuid4(), "cache miss", config=DENSE_ONLY)

    assert result.timings.embed_ms >= 50
    assert result.timings.search_ms < 50
    assert result.timings.total_ms >= result.timings.embed_ms + result.timings.search_ms


HISTORY = [
    ChatTurn(role="user", content="what speeds up Qdrant?"),
    ChatTurn(role="assistant", content="1. HNSW tuning 2. scalar quantization"),
]


async def test_a_follow_up_is_searched_and_reranked_as_its_standalone_question():
    """A follow-up means nothing to BM25 or a cross-encoder; the condensed question does."""
    condenser = FakeCondenser("how does scalar quantization speed up Qdrant?")
    reranker = FakeReranker()
    pipeline, parts = build(condenser=condenser, reranker=reranker)
    config = SPARSE_ONLY.model_copy(
        update={"rerank_strategy": "bge", "rerank_top_k": 2, "final_top_k": 2}
    )

    result = await pipeline.aretrieve(
        uuid.uuid4(), "how does the second one work?", config=config, history=HISTORY
    )

    assert condenser.calls == [("how does the second one work?", HISTORY, 2000)]
    assert parts["sparse_encoder"].queries == ["how does scalar quantization speed up Qdrant?"]
    assert reranker.calls == [("how does scalar quantization speed up Qdrant?", 2, 2)]
    # The user's words are kept as asked; the condensed question sits beside them.
    assert result.original_query == "how does the second one work?"
    assert result.standalone_query == "how does scalar quantization speed up Qdrant?"
    assert result.timings.condense_ms > 0
    assert result.timings.total_ms >= result.timings.condense_ms + result.timings.search_ms


async def test_the_rewriter_receives_the_standalone_question():
    rewriter = FakeRewriter(["rewritten"])
    pipeline, _ = build(condenser=FakeCondenser("standalone"), rewriter=rewriter)
    config = SPARSE_ONLY.model_copy(update={"rewrite_strategy": "hyde"})

    await pipeline.aretrieve(uuid.uuid4(), "and that?", config=config, history=HISTORY)

    assert rewriter.calls == [("standalone", "hyde")]


@pytest.mark.parametrize("history", [None, []])
async def test_without_history_nothing_is_condensed(history):
    """Single-turn eval runs must not pay for, or be changed by, a stage they cannot use."""
    condenser = FakeCondenser("unused")
    pipeline, parts = build(condenser=condenser)

    result = await pipeline.aretrieve(
        uuid.uuid4(), "cache miss", config=SPARSE_ONLY, history=history
    )

    assert condenser.calls == []
    assert parts["sparse_encoder"].queries == ["cache miss"]
    assert result.standalone_query == "cache miss"
    assert result.timings.condense_ms == 0.0


async def test_a_zero_history_budget_turns_condensing_off():
    pipeline, parts = build()  # no condenser, and none needed
    config = SPARSE_ONLY.model_copy(update={"condense_history_max_tokens": 0})

    result = await pipeline.aretrieve(uuid.uuid4(), "and that?", config=config, history=HISTORY)

    assert parts["sparse_encoder"].queries == ["and that?"]
    assert result.standalone_query == "and that?"


async def test_history_with_condensing_on_and_no_condenser_fails_loudly():
    pipeline, _ = build()

    with pytest.raises(ValueError, match="query condenser"):
        await pipeline.aretrieve(uuid.uuid4(), "and that?", config=SPARSE_ONLY, history=HISTORY)


@pytest.mark.parametrize(
    ("overrides", "update", "message"),
    [
        ({"sparse_encoder": None}, {}, "SparseEncoder"),
        ({}, {"rewrite_strategy": "hyde"}, "query rewriter"),
        ({}, {"rerank_strategy": "cohere"}, "reranker"),
    ],
)
async def test_a_config_naming_a_stage_this_pipeline_cannot_run_fails_loudly(
    overrides, update, message
):
    """Silently skipping the stage would produce a plausible number for a different
    config than the one the result file names."""
    pipeline, _ = build(**overrides)
    config = SPARSE_ONLY.model_copy(update=update)

    with pytest.raises(ValueError, match=message):
        await pipeline.aretrieve(uuid.uuid4(), "cache miss", config=config)


# ---------------------------------------------------------------------------
# Source scoping: handed to the store, never re-applied here
# ---------------------------------------------------------------------------


async def test_source_ids_reach_every_search_call():
    """With rewrites, each concurrent search must carry the scope, not just the first."""
    source_ids = [uuid.uuid4(), uuid.uuid4()]
    pipeline, parts = build(rewriter=FakeRewriter(["a", "b", "c"]))
    config = SPARSE_ONLY.model_copy(update={"rewrite_strategy": "multi-query"})

    result = await pipeline.aretrieve(
        uuid.uuid4(), "original", config=config, source_ids=source_ids
    )

    calls = parts["vector_store"].calls
    assert len(calls) == 3
    assert all(call["source_ids"] == source_ids for call in calls)
    assert result.source_ids == source_ids


async def test_no_source_ids_searches_the_whole_notebook():
    pipeline, parts = build()

    result = await pipeline.aretrieve(uuid.uuid4(), "cache miss", config=SPARSE_ONLY)

    (call,) = parts["vector_store"].calls
    assert call["source_ids"] is None
    assert result.source_ids is None


async def test_the_pipeline_does_not_filter_what_the_store_returns():
    """Scoping lives in Qdrant. A second filter here would hide a store that dropped it.

    The fake store ignores `source_ids` and returns a chunk from outside the selection;
    the pipeline must pass it through rather than quietly repairing the result.
    """
    pipeline, _ = build()

    result = await pipeline.aretrieve(
        uuid.uuid4(), "cache miss", config=SPARSE_ONLY, source_ids=[uuid.uuid4()]
    )

    assert [item.chunk.chunk_index for item in result.chunks] == [0, 1]


async def test_an_empty_source_selection_runs_no_stage_at_all():
    """Nothing can match, so no LLM call is spent condensing or rewriting for it."""
    condenser = FakeCondenser("standalone")
    rewriter = FakeRewriter(["a", "b"])
    pipeline, parts = build(condenser=condenser, rewriter=rewriter)
    config = SPARSE_ONLY.model_copy(update={"rewrite_strategy": "multi-query"})

    result = await pipeline.aretrieve(
        uuid.uuid4(), "and that?", config=config, history=HISTORY, source_ids=[]
    )

    assert result.chunks == []
    assert result.candidate_count == 0
    assert result.source_ids == []
    assert condenser.calls == []
    assert rewriter.calls == []
    assert parts["embedding_service"].batches == []
    assert parts["vector_store"].calls == []
