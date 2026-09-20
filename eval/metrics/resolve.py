# /eval/metrics/resolve.py
"""Evidence spans → which retrieved chunk covers which span (`evaluation.md` §3.1).

The judgement step `retrieval.py` deliberately leaves out. Ground truth is anchored to
character spans of a document's canonical text, never to chunk ids, because chunk ids
are a function of the chunker and every re-chunking would orphan every label. This
module is where the two coordinate systems meet: a chunk's `[char_start, char_end)`
(recorded by the chunker while cutting) against a span's `[char_start, char_end)`
(recorded by the annotator), both offsets into `LoadedDocument.canonical()`.

The output is the `covered` shape `retrieval.py` takes — one set of evidence-span
indices per retrieved chunk, in rank order — so a harness resolves once and feeds all
the metrics from that single pass.

Span identity is the span's index in its entry's `evidence` list. Not the
`(source_id, start, end)` triple: two spans in one entry may legitimately be equal in
everything but intent (§3.3 `all` mode counts them separately), and an index is the one
key that cannot collide within an entry, which is the only scope recall is computed in.
"""

from collections.abc import Sequence

from eval.schemas import EvidenceSpan
from rag.schemas import Chunk

# §3.1: a chunk is relevant when it overlaps a span by at least this many characters.
# Large enough that a chunk whose carried-over overlap grazes the first words of a span
# does not count as having retrieved it; small enough that a chunk holding the key
# sentence of a long span does.
DEFAULT_MIN_OVERLAP_CHARS = 50


class UnresolvableChunkError(ValueError):
    """A retrieved chunk has no character offsets, so it cannot be judged at all.

    Points ingested before `Chunk.char_start` existed still validate (the fields are
    optional so old payloads load), but they carry no position. Scoring such a chunk
    as irrelevant would be the quiet failure — recall would drop for a reason no
    report could show — so the run stops and says to re-ingest instead.
    """


def overlap_chars(a_start: int, a_end: int, b_start: int, b_end: int) -> int:
    """Characters shared by two half-open ranges; 0 when they are disjoint or touch."""
    return max(0, min(a_end, b_end) - max(a_start, b_start))


def required_overlap(span: EvidenceSpan, min_overlap_chars: int) -> int:
    """The overlap that counts as covering `span`: the threshold, capped at its length.

    Capped because a span shorter than the threshold — a one-cell table answer, a date
    — could otherwise never be covered by any chunk, even one that contains it whole.
    Containing the entire span is the strongest overlap possible, so it must count.
    """
    return min(min_overlap_chars, span.char_end - span.char_start)


def spans_covered_by(
    chunk: Chunk,
    evidence: Sequence[EvidenceSpan],
    min_overlap_chars: int = DEFAULT_MIN_OVERLAP_CHARS,
) -> frozenset[int]:
    """Indices of the spans in `evidence` this one chunk covers.

    A span is covered only by a chunk of the *same source*: offsets are per-document,
    so character 4520 of the RFC and character 4520 of a PDF are unrelated positions
    that would overlap arithmetically and mean nothing.

    Raises:
        UnresolvableChunkError: If the chunk has no offsets (see the class).
    """
    if chunk.char_start is None or chunk.char_end is None:
        raise UnresolvableChunkError(
            f"chunk {chunk.source_id}#{chunk.chunk_index} has no char_start/char_end; "
            "it was ingested before chunk offsets existed. Re-ingest the eval corpus "
            "(run_eval.py --reingest)."
        )

    return frozenset(
        index
        for index, span in enumerate(evidence)
        if span.source_id == chunk.source_id
        and overlap_chars(chunk.char_start, chunk.char_end, span.char_start, span.char_end)
        >= required_overlap(span, min_overlap_chars)
    )


def resolve(
    chunks: Sequence[Chunk],
    evidence: Sequence[EvidenceSpan],
    min_overlap_chars: int = DEFAULT_MIN_OVERLAP_CHARS,
) -> list[frozenset[int]]:
    """Rank-ordered span coverage for a ranking: the `covered` input of `retrieval.py`.

    An empty `evidence` (an `unanswerable` entry) resolves every chunk to the empty
    set rather than raising: which chunks came back is still worth recording for such
    a question, and it is `recall_at_k`, not resolution, that refuses to score it.
    """
    if min_overlap_chars <= 0:
        # 0 would make a chunk that merely touches a span "cover" it, and a negative
        # threshold would make every same-source chunk relevant — both read as a
        # retriever that suddenly got better.
        raise ValueError(f"min_overlap_chars must be positive, got {min_overlap_chars}")
    return [spans_covered_by(chunk, evidence, min_overlap_chars) for chunk in chunks]
