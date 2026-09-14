# /tests/unit/rag/test_retrieval_pipeline.py
"""What `RetrievalPipeline` does with a config, against fakes for every collaborator.

Every stage here is optional, so most of what can go wrong is a stage that silently
does not run, or one that runs with the wrong input — a query encoded as a document,
duplicate chunks filling `final_top_k`, a missing reranker swallowing the results.
None of those raise in production, so they are pinned here instead.

Protocols in this codebase are structural (`typing.Protocol`), so these fakes are the
real interface check: if a signature drifts, these calls stop matching.
"""

import uuid

import pytest

from rag.retrieval.pipeline import RetrievalPipeline
from rag.schemas import Chunk, RetrievalConfig, ScoredChunk, SparseVector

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


class FakeRewriter:
    def __init__(self, rewrites: list[str]) -> None:
        self._rewrites = rewrites

    async def arewrite(self, query: str, strategy: str) -> list[str]:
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
