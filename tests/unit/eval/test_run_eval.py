# /tests/unit/eval/test_run_eval.py
"""The harness's pure half: dataset validation, scoring, aggregation, the question loop.

No Qdrant and no embedding model — `evaluate` takes a retriever factory, and here it is
a fake that returns canned rankings. What needs Docker (`ensure_ingested`, `run`) is
thin wiring over code tested elsewhere; what is tested here is every decision that
turns a ranking into a number.
"""

import asyncio
import uuid
from decimal import Decimal

import pytest

from eval.corpus import load_manifest
from eval.run_eval import (
    EvalConfig,
    aggregate,
    check_dataset,
    cost,
    evaluate,
    index_notebook_id,
    score_question,
    summarize,
)
from eval.schemas import EvidenceSpan, QAPair, load_dataset
from rag.schemas import Chunk, RetrievalConfig, RetrievalResult, ScoredChunk, StageTimings
from services.llm.schemas import LLMUsage

DOC = uuid.UUID("00000000-0000-0000-0000-00000000000a")
CONFIG = EvalConfig(ks=[2, 4], retrieval=RetrievalConfig(rewrite_strategy="none", final_top_k=4))


def entry(
    id: str = "q1",
    answer_type: str = "factoid",
    support_mode: str = "any",
    spans: list[tuple[int, int]] | None = None,
    origin: str = "authored",
) -> QAPair:
    spans = [(0, 100)] if spans is None and answer_type != "unanswerable" else spans or []
    return QAPair(
        id=id,
        question=f"question {id}?",
        expected_answer="answer",
        answer_type=answer_type,
        support_mode=support_mode,
        evidence=[EvidenceSpan(source_id=DOC, char_start=s, char_end=e) for s, e in spans],
        notebook_id="nb",
        origin=origin,
    )


def result(ranges: list[tuple[int, int]], search_ms: float = 10.0) -> RetrievalResult:
    """A ranking of chunks at the given offsets, best first."""
    return RetrievalResult(
        chunks=[
            ScoredChunk(
                chunk=Chunk(
                    source_id=DOC, source_type="text", chunk_index=i, text="x",
                    section_path=[], char_start=s, char_end=e,
                ),
                score=1.0 - i / 10,
                source="dense",
            )
            for i, (s, e) in enumerate(ranges)
        ],
        original_query="q",
        standalone_query="q",
        rewritten_query=["q"],
        config=CONFIG.retrieval,
        timings=StageTimings(search_ms=search_ms),
        candidate_count=len(ranges),
    )


MISS = (9000, 9500)

# ---------------------------------------------------------------------------
# The committed dataset
# ---------------------------------------------------------------------------


def test_committed_dataset_loads_and_points_only_at_corpus_sources():
    """A span naming a source outside the manifest could never be covered: it would
    score 0 forever and read as a retrieval failure."""
    entries = load_dataset()
    assert entries
    assert check_dataset(entries, load_manifest()) == "eval_notebook_001"


def test_answerable_entries_need_evidence_and_unanswerable_ones_must_not_have_it():
    with pytest.raises(ValueError):
        entry(answer_type="factoid", spans=[])
    with pytest.raises(ValueError):
        entry(answer_type="unanswerable", spans=[(0, 100)])


# ---------------------------------------------------------------------------
# EvalConfig
# ---------------------------------------------------------------------------


def test_default_config_does_not_rewrite():
    """HyDE by default would make the baseline depend on a chat model's output."""
    assert EvalConfig().retrieval.rewrite_strategy == "none"


def test_config_refuses_a_k_beyond_what_the_pipeline_returns():
    with pytest.raises(ValueError, match="final_top_k"):
        EvalConfig(ks=[5, 20], retrieval=RetrievalConfig(rewrite_strategy="none"))


def test_config_hash_ignores_the_name_but_not_the_settings():
    a = EvalConfig(name="a")
    assert a.config_hash() == EvalConfig(name="b").config_hash()
    assert a.config_hash() != EvalConfig(min_overlap_chars=80).config_hash()


def test_index_id_follows_chunking_not_retrieval():
    """Two retrieval configs share an index; a new chunk size gets a fresh one."""
    models = {"embedding": "m"}
    base = index_notebook_id("nb", "sha256:c", EvalConfig(), models)
    other_retrieval = EvalConfig(
        retrieval=RetrievalConfig(
            rewrite_strategy="none", dense_enabled=True, sparse_enabled=False,
            fusion_strategy="none",
        )
    )
    assert index_notebook_id("nb", "sha256:c", other_retrieval, models) == base

    rechunked = EvalConfig(chunk={"chunk_size": 256})
    assert index_notebook_id("nb", "sha256:c", rechunked, models) != base
    assert index_notebook_id("nb", "sha256:other", EvalConfig(), models) != base
    assert index_notebook_id("nb", "sha256:c", EvalConfig(), {"embedding": "n"}) != base


# ---------------------------------------------------------------------------
# score_question
# ---------------------------------------------------------------------------


def test_any_mode_scores_hit_and_leaves_recall_empty():
    row = score_question(entry(), result([MISS, (0, 100), MISS, MISS]), CONFIG)
    m = row.metrics
    assert m["precision_at_2"] == 1 / 2
    assert m["precision_at_4"] == 1 / 4
    assert m["hit_at_2"] == 1.0
    assert m["recall_at_2"] is None  # §4.1: never mixed with `any`-mode hit
    assert m["ceiling_at_2"] == 1.0
    assert m["reciprocal_rank"] == 1 / 2
    assert row.retrieved[1].covered == [0]
    assert row.retrieved[0].covered == []


def test_all_mode_ceiling_needs_every_span():
    """Finding one link of a two-link chain is recall 0.5 and no ceiling success."""
    e = entry(answer_type="multi_hop", support_mode="all", spans=[(0, 100), (5000, 5100)])
    row = score_question(e, result([(0, 100), MISS, MISS, (5000, 5100)]), CONFIG)
    m = row.metrics
    assert m["hit_at_2"] is None
    assert m["recall_at_2"] == 1 / 2
    assert m["ceiling_at_2"] == 0.0
    assert m["recall_at_4"] == 1.0
    assert m["ceiling_at_4"] == 1.0


def test_unanswerable_entries_carry_no_retrieval_metric():
    row = score_question(entry(answer_type="unanswerable"), result([MISS, MISS]), CONFIG)
    assert all(value is None for value in row.metrics.values())
    assert len(row.retrieved) == 2  # still recorded


# ---------------------------------------------------------------------------
# aggregate / summarize
# ---------------------------------------------------------------------------


def test_aggregate_averages_only_where_a_metric_applies():
    rows = [
        score_question(entry("a"), result([(0, 100), MISS, MISS, MISS]), CONFIG),
        score_question(entry("b"), result([MISS, MISS, MISS, MISS]), CONFIG),
        score_question(entry("c", answer_type="unanswerable"), result([MISS]), CONFIG),
    ]
    agg = aggregate(rows)
    assert agg["n"] == 3
    assert agg["n_answerable"] == 2
    # (1 + 0) / 2 — the unanswerable row is absent, not a zero.
    assert agg["hit_at_2"] == 1 / 2
    assert agg["mrr"] == (1 + 0) / 2
    assert agg["recall_at_2"] is None  # no `all`-mode row in the set


def test_summarize_splits_by_answer_type_and_origin():
    rows = [
        score_question(entry("a"), result([(0, 100)] * 4), CONFIG),
        score_question(entry("b", origin="promoted"), result([MISS] * 4), CONFIG),
    ]
    summary = summarize(rows)
    assert summary["overall"]["hit_at_2"] == 1 / 2
    assert summary["authored_only"]["hit_at_2"] == 1.0
    assert set(summary["by_answer_type"]) == {"factoid"}


# ---------------------------------------------------------------------------
# cost
# ---------------------------------------------------------------------------


def usage(operation: str, usd: str | None) -> LLMUsage:
    return LLMUsage(
        operation=operation, provider="openai", model="m", input_tokens=10, output_tokens=2,
        cost_usd=Decimal(usd) if usd is not None else None,
        pricing_version="2026-08-01" if usd is not None else None,
        latency_ms=5, status="ok",
    )


def test_cost_splits_by_operation_and_counts_unpriced_calls():
    c = cost([usage("hyde", "0.01"), usage("hyde", "0.02"), usage("judge", None)])
    assert c.total_usd == "0.03"
    assert c.unpriced_calls == 1
    assert c.by_operation["hyde"].calls == 2
    assert c.by_operation["hyde"].input_tokens == 20
    assert c.by_operation["judge"].usd == "0"
    assert c.pricing_version == "2026-08-01"


# ---------------------------------------------------------------------------
# evaluate
# ---------------------------------------------------------------------------


class FakeRetriever:
    """Returns a canned ranking per question, finishing in reverse order."""

    def __init__(self, sink, rankings: dict[str, list[tuple[int, int]]], order: list[str]):
        self._sink = sink
        self._rankings = rankings
        self._order = order

    async def aretrieve(self, notebook_id, query, config=None, history=None, source_ids=None):
        question_id = query.removeprefix("question ").removesuffix("?")
        # Later questions finish first, so a loop that appended in completion order
        # would come out reversed.
        await asyncio.sleep(0.001 * (len(self._order) - self._order.index(question_id)))
        self._sink.record(usage("hyde", "0.5"))
        return result(self._rankings[question_id])


async def test_evaluate_returns_rows_in_dataset_order_with_per_question_cost():
    entries = [entry("a"), entry("b"), entry("c")]
    rankings = {"a": [(0, 100)], "b": [MISS], "c": [MISS, (0, 100)]}
    order = [e.id for e in entries]

    rows, records = await evaluate(
        entries,
        lambda sink: FakeRetriever(sink, rankings, order),
        uuid.uuid4(),
        EvalConfig(ks=[1], retrieval=RetrievalConfig(rewrite_strategy="none", final_top_k=2)),
        concurrency=3,
    )

    assert [row.id for row in rows] == ["a", "b", "c"]
    assert [row.metrics["hit_at_1"] for row in rows] == [1.0, 0.0, 0.0]
    assert [row.usd for row in rows] == ["0.5", "0.5", "0.5"]
    assert len(records) == 3


async def test_evaluate_fails_the_run_when_one_question_fails():
    """A result file missing a question cannot be paired against a baseline."""

    class Broken:
        async def aretrieve(self, **kwargs):
            raise RuntimeError("qdrant went away")

    with pytest.raises(ExceptionGroup):
        await evaluate([entry("a")], lambda sink: Broken(), uuid.uuid4(), CONFIG)
