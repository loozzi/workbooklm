# /tests/unit/eval/test_retrieval_metrics.py
"""The retrieval metrics, checked against numbers computed by hand.

Every expectation below is a literal fraction or a written-out sum, never the module's
own arithmetic rearranged — a test that recomputes `sum(...) / k` the way the function
does would agree with it while both are wrong. These four numbers decide which chunker,
which reranker and which top-k ship, and a metric that is quietly off by a rank or
double-counts a span never announces itself: the report still looks like a report.

Definitions come from `evaluation.md` §4.1.
"""

import pytest

from eval.metrics.retrieval import (
    hit_at_k,
    mrr,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
    relevance_flags,
)

# One ranking reused across the rank-order metrics: hits at 1-indexed ranks 2 and 4.
RANKING = [False, True, False, True, False]


# ---------------------------------------------------------------------------
# precision@k
# ---------------------------------------------------------------------------


def test_precision_counts_hits_within_the_window_only():
    assert precision_at_k(RANKING, k=5) == 2 / 5
    # The hit at rank 4 is outside the window; only rank 2 counts.
    assert precision_at_k(RANKING, k=3) == 1 / 3
    assert precision_at_k(RANKING, k=1) == 0.0


def test_precision_denominator_is_k_even_when_fewer_chunks_came_back():
    """§4.1: a retriever returning 3 when 5 were asked for is penalized, not excused."""
    short_ranking = [True, True, False]
    assert precision_at_k(short_ranking, k=5) == 2 / 5
    # Not 2/3 — that is what a len()-based denominator would report.
    assert precision_at_k(short_ranking, k=5) != 2 / 3


def test_precision_is_configurable_per_k_and_bounded():
    assert precision_at_k([True, True], k=2) == 1.0
    assert precision_at_k([False, False], k=2) == 0.0


def test_precision_rejects_a_non_positive_k():
    with pytest.raises(ValueError):
        precision_at_k(RANKING, k=0)
    with pytest.raises(ValueError):
        precision_at_k(RANKING, k=-1)


# ---------------------------------------------------------------------------
# recall@k — span coverage, the one most easily wrong by inspection
# ---------------------------------------------------------------------------

EVIDENCE = {"span_a", "span_b", "span_c"}

# Rank order: a miss, then two chunks both overlapping span_a, then span_b.
COVERAGE = [set(), {"span_a"}, {"span_a"}, {"span_b"}]


def test_recall_is_the_fraction_of_evidence_spans_covered():
    # Top 3 reach span_a only, and the two chunks covering it are one covered span.
    assert recall_at_k(COVERAGE, EVIDENCE, k=3) == 1 / 3
    # Not 2/3 — that is the answer if repeated coverage of one span is counted twice.
    assert recall_at_k(COVERAGE, EVIDENCE, k=3) != 2 / 3
    assert recall_at_k(COVERAGE, EVIDENCE, k=4) == 2 / 3


def test_recall_reaches_one_only_when_every_span_is_covered():
    covered = [{"span_a", "span_b"}, {"span_c"}]
    assert recall_at_k(covered, EVIDENCE, k=2) == 1.0
    assert recall_at_k(covered, EVIDENCE, k=1) == 2 / 3


def test_recall_ignores_spans_belonging_to_another_question():
    """A chunk may overlap evidence for a different entry in the same eval notebook."""
    covered = [{"span_a", "span_from_another_question"}]
    assert recall_at_k(covered, EVIDENCE, k=5) == 1 / 3


def test_recall_denominator_deduplicates_the_evidence_list():
    # A dataset entry repeating a span id must not make full coverage score 1/2.
    assert recall_at_k([{"span_a"}, {"span_b"}], ["span_a", "span_b", "span_a"], k=2) == 1.0


def test_recall_with_no_hits_is_zero():
    assert recall_at_k([set(), set()], EVIDENCE, k=2) == 0.0


def test_recall_refuses_a_question_with_no_evidence():
    """Unanswerable entries are scored by abstention (§4.3); a fake 0.0 would skew the mean."""
    with pytest.raises(ValueError):
        recall_at_k(COVERAGE, set(), k=5)


# ---------------------------------------------------------------------------
# hit@k
# ---------------------------------------------------------------------------


def test_hit_is_one_when_any_top_k_chunk_is_relevant():
    # RANKING's first hit is at rank 2.
    assert hit_at_k(RANKING, k=2) == 1.0
    assert hit_at_k(RANKING, k=1) == 0.0
    assert hit_at_k([False, False, False], k=3) == 0.0


def test_hit_counts_one_however_many_hits_there_are():
    """`any` mode: three paraphrases of one fact are one success, not three."""
    assert hit_at_k([True, True, True], k=3) == 1.0


def test_hit_rejects_a_non_positive_k():
    with pytest.raises(ValueError):
        hit_at_k(RANKING, k=0)


# ---------------------------------------------------------------------------
# MRR
# ---------------------------------------------------------------------------


def test_reciprocal_rank_uses_the_first_hit_and_is_one_indexed():
    assert reciprocal_rank(RANKING) == 1 / 2
    assert reciprocal_rank([True, True, True]) == 1.0
    assert reciprocal_rank([False, False, True]) == 1 / 3


def test_reciprocal_rank_is_zero_when_nothing_relevant_was_found():
    assert reciprocal_rank([False, False]) == 0.0
    assert reciprocal_rank([]) == 0.0


def test_mrr_averages_over_queries():
    # 1/2 + 1 + 0 + 1/4, over four queries.
    run = [RANKING, [True], [False, False], [False, False, False, True]]
    assert mrr(run) == pytest.approx((0.5 + 1.0 + 0.0 + 0.25) / 4)


def test_mrr_rejects_an_empty_run():
    with pytest.raises(ValueError):
        mrr([])


# ---------------------------------------------------------------------------
# nDCG@k
# ---------------------------------------------------------------------------


def test_ndcg_discounts_by_log2_of_the_one_indexed_rank():
    # Hits at ranks 2 and 3:  DCG = 1/log2(3) + 1/log2(4) = 0.6309298 + 0.5
    # Ideal puts both first:  IDCG = 1/log2(2) + 1/log2(3) = 1 + 0.6309298
    expected = (0.6309297535714575 + 0.5) / (1.0 + 0.6309297535714575)
    assert ndcg_at_k([False, True, True], k=3) == pytest.approx(expected)
    assert ndcg_at_k([False, True, True], k=3) == pytest.approx(0.6934264)


def test_ndcg_is_one_when_every_hit_is_already_at_the_top():
    assert ndcg_at_k([True, True, False, False], k=4) == 1.0
    assert ndcg_at_k([True, False], k=2) == 1.0


def test_ndcg_rewards_the_better_ordering_of_the_same_hits():
    assert ndcg_at_k([True, False, False, True], k=4) > ndcg_at_k([False, True, True, False], k=4)


def test_ndcg_is_zero_when_no_relevant_chunk_was_retrieved():
    assert ndcg_at_k([False, False], k=2) == 0.0
    # Also when the ideal is stated explicitly: nothing found, nothing to order.
    assert ndcg_at_k([False, False], k=2, total_relevant=3) == 0.0


def test_ndcg_against_a_corpus_wide_ideal_penalizes_what_was_never_retrieved():
    """Two of three relevant chunks retrieved, both at the top: perfect order, imperfect set."""
    # DCG = 1 + 1/log2(3);  IDCG over 3 ideal hits = 1 + 1/log2(3) + 1/log2(4)
    dcg = 1.0 + 0.6309297535714575
    idcg = dcg + 0.5
    assert ndcg_at_k([True, True, False], k=3, total_relevant=3) == pytest.approx(dcg / idcg)
    # The same ranking judged on its own contents alone is a perfect 1.0.
    assert ndcg_at_k([True, True, False], k=3) == 1.0


def test_ndcg_ideal_cannot_exceed_k():
    # 5 relevant chunks exist but only 2 slots are graded, so the ideal is 2 hits, not 5.
    assert ndcg_at_k([True, True], k=2, total_relevant=5) == 1.0


def test_ndcg_rejects_a_non_positive_k():
    with pytest.raises(ValueError):
        ndcg_at_k(RANKING, k=0)


# ---------------------------------------------------------------------------
# The bridge between the two input shapes
# ---------------------------------------------------------------------------


def test_relevance_flags_marks_a_chunk_relevant_when_it_covers_any_span():
    assert relevance_flags(COVERAGE) == [False, True, True, True]


def test_the_two_shapes_agree_on_one_resolved_ranking():
    flags = relevance_flags(COVERAGE)
    assert precision_at_k(flags, k=4) == 3 / 4
    # Precision counts three relevant chunks; recall counts the two spans they cover.
    assert recall_at_k(COVERAGE, EVIDENCE, k=4) == 2 / 3
    assert reciprocal_rank(flags) == 1 / 2
