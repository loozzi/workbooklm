# /eval/metrics/retrieval.py
"""Ranked-retrieval metrics: precision@k, recall@k, hit@k, MRR, nDCG@k (`evaluation.md` §4.1).

Pure arithmetic over an already-judged ranking. Deciding *whether* a retrieved chunk is
relevant is span resolution (§3.1: a chunk is relevant when it overlaps an evidence span
by at least `min_overlap_chars`) and stays in the harness, so these functions never see a
`Chunk`, a span, or a config. That is what makes them testable against hand-computed
numbers — the thing this module exists to be, since a quietly wrong recall would bias
every chunking and reranking decision made from it without ever failing loudly.

Two input shapes, because recall genuinely needs more information than the other three:

- `relevance` — one bool per retrieved chunk, in rank order. Enough for precision, MRR
  and nDCG, which only ask "was position *i* a hit?".
- `covered` — one collection of evidence-span ids per retrieved chunk, in rank order.
  Recall counts *spans covered*, not chunks retrieved (§4.1: `|spans covered by R_k| / |E|`),
  and three chunks that all overlap the same span cover one span, not three. Collapsing
  that to a bool first is exactly the arithmetic error the metric must not make.

`relevance_flags` derives the first from the second, so a harness resolves spans once and
feeds all four metrics from one pass.
"""

from collections.abc import Collection, Hashable, Iterable, Sequence
from math import log2


def _require_positive_k(k: int) -> None:
    """k = 0 would divide by zero and k < 0 would silently slice from the end of the list.

    Both are caller bugs (a misread config, an off-by-one), and both produce a plausible
    number rather than an error if left alone — 0.0 reads as "the retriever found nothing".
    """
    if k <= 0:
        raise ValueError(f"k must be a positive integer, got {k}")


def relevance_flags(covered: Sequence[Collection[Hashable]]) -> list[bool]:
    """Rank-ordered "was this chunk relevant?" flags from rank-ordered span coverage."""
    return [bool(spans) for spans in covered]


def precision_at_k(relevance: Sequence[bool], k: int) -> float:
    """`|{c ∈ R_k : rel(c)}| / k` (§4.1).

    The denominator is `k`, not `len(relevance)`: a retriever asked for 5 chunks that
    returns 3 relevant ones out of 3 scores 0.6, not 1.0. Returning fewer results than
    requested is a real failure — a filter that is too aggressive, a collection with too
    few points — and a `len()` denominator would report it as perfect precision.
    """
    _require_positive_k(k)
    return sum(relevance[:k]) / k


def recall_at_k(
    covered: Sequence[Collection[Hashable]],
    evidence: Collection[Hashable],
    k: int,
) -> float:
    """`|spans covered by R_k| / |E|` (§4.1, `support_mode = all`).

    `covered[i]` is the set of evidence-span ids the chunk at rank *i* overlaps; a span is
    covered if *any* top-k chunk overlaps it, so the numerator is the size of the union
    and repeated coverage of one span adds nothing.

    Empty `evidence` raises rather than returning 0.0 or 1.0. A question with no evidence
    is an `unanswerable` entry (§3.5), whose retrieval is scored by abstention (§4.3), not
    by recall; averaging a made-up value for that stratum into the mean would move the
    headline number for a reason no one could find later.
    """
    _require_positive_k(k)

    # A set, not len(evidence): a duplicated span id in the dataset would otherwise inflate
    # the denominator and cap recall below 1.0 for a retriever that found everything.
    required = set(evidence)
    if not required:
        raise ValueError("recall_at_k needs at least one evidence span; see evaluation.md §3.5")

    found: set[Hashable] = set()
    for spans in covered[:k]:
        found.update(spans)

    # Intersect: a chunk may overlap a span belonging to another question in the same
    # notebook, and that must not count toward this question's denominator-bounded score.
    return len(found & required) / len(required)


def hit_at_k(relevance: Sequence[bool], k: int) -> float:
    """`1` if any of the top-k chunks is relevant, else `0` (§4.1, `support_mode = any`).

    A float rather than a bool so it averages like every other metric here. Reported
    beside `all`-mode recall and never averaged with it: an `any` question asks "was
    one answering passage found?", an `all` question "was the whole chain found?", and
    a mean over both answers neither.
    """
    _require_positive_k(k)
    return 1.0 if any(relevance[:k]) else 0.0


def reciprocal_rank(relevance: Sequence[bool]) -> float:
    """`1 / rank of the first relevant chunk`, 0.0 if none. Rank is 1-indexed (§4.1)."""
    for index, is_relevant in enumerate(relevance):
        if is_relevant:
            return 1.0 / (index + 1)
    return 0.0


def mrr(relevances: Iterable[Sequence[bool]]) -> float:
    """Mean reciprocal rank over a set of queries (§4.1).

    Takes the whole run rather than a list of per-query scores so the "mean of nothing"
    case is caught here instead of producing a nan that propagates into a report.
    """
    ranks = [reciprocal_rank(relevance) for relevance in relevances]
    if not ranks:
        raise ValueError("mrr needs at least one query")
    return sum(ranks) / len(ranks)


def ndcg_at_k(relevance: Sequence[bool], k: int, total_relevant: int | None = None) -> float:
    """Normalized DCG at k with binary gains (§4.1), 1-indexed with a `log2(rank + 1)` discount.

    The ideal ranking puts `min(total_relevant, k)` relevant chunks in the top positions.
    `total_relevant` defaults to the number of relevant chunks actually retrieved, which
    makes the metric describe the ordering of what came back — the question a reranker
    answers. Pass the corpus-wide count instead to fold in what retrieval missed entirely;
    the two differ whenever recall is below 1.0, so the choice belongs to the caller.

    Secondary to MRR by design: with binary relevance it adds little, and it is reported
    but never gated (§4.1, §8.2).
    """
    _require_positive_k(k)

    top_k = relevance[:k]
    dcg = sum(
        1.0 / log2(rank + 1) for rank, is_relevant in enumerate(top_k, start=1) if is_relevant
    )

    ideal_hits = sum(top_k) if total_relevant is None else min(total_relevant, k)
    if ideal_hits <= 0:
        # No relevant chunk exists to rank, so there is no ordering to be graded on.
        return 0.0

    idcg = sum(1.0 / log2(rank + 1) for rank in range(1, ideal_hits + 1))
    return dcg / idcg
