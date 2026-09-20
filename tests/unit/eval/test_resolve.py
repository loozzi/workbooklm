# /tests/unit/eval/test_resolve.py
"""Span resolution: which retrieved chunk counts as having found which evidence span.

Every metric in the harness sits on top of this judgement, so it is tested on its
edges — the exact threshold, a touching boundary, a span shorter than the threshold,
the same offsets in a different document — where an off-by-one would move recall
without ever raising.

Definitions come from `evaluation.md` §3.1.
"""

import uuid

import pytest

from eval.metrics.resolve import (
    UnresolvableChunkError,
    overlap_chars,
    resolve,
    spans_covered_by,
)
from eval.schemas import EvidenceSpan
from rag.schemas import Chunk

DOC = uuid.UUID("00000000-0000-0000-0000-00000000000a")
OTHER_DOC = uuid.UUID("00000000-0000-0000-0000-00000000000b")


def chunk(start: int | None, end: int | None, source_id: uuid.UUID = DOC, index: int = 0) -> Chunk:
    return Chunk(
        source_id=source_id,
        source_type="text",
        chunk_index=index,
        text="x",
        section_path=[],
        char_start=start,
        char_end=end,
    )


def span(start: int, end: int, source_id: uuid.UUID = DOC) -> EvidenceSpan:
    return EvidenceSpan(source_id=source_id, char_start=start, char_end=end)


# ---------------------------------------------------------------------------
# overlap_chars
# ---------------------------------------------------------------------------


def test_overlap_of_half_open_ranges():
    assert overlap_chars(0, 100, 50, 150) == 50
    assert overlap_chars(50, 150, 0, 100) == 50  # symmetric
    assert overlap_chars(0, 100, 20, 30) == 10  # containment
    # Half-open: [0, 100) and [100, 200) share no character.
    assert overlap_chars(0, 100, 100, 200) == 0
    assert overlap_chars(0, 10, 500, 600) == 0  # disjoint is 0, never negative


# ---------------------------------------------------------------------------
# spans_covered_by
# ---------------------------------------------------------------------------


def test_threshold_is_inclusive():
    evidence = [span(100, 300)]
    # Exactly 50 characters of overlap: [250, 300).
    assert spans_covered_by(chunk(0, 150), evidence, min_overlap_chars=50) == {0}
    # 49 characters: [100, 149).
    assert spans_covered_by(chunk(0, 149), evidence, min_overlap_chars=50) == frozenset()


def test_a_span_shorter_than_the_threshold_is_covered_by_containing_it():
    """A 20-character span (a date, one table cell) must still be findable at 50."""
    evidence = [span(100, 120)]
    assert spans_covered_by(chunk(0, 500), evidence, min_overlap_chars=50) == {0}
    # Containing only part of it is not enough: 19 of 20 characters.
    assert spans_covered_by(chunk(0, 119), evidence, min_overlap_chars=50) == frozenset()


def test_offsets_in_another_document_never_count():
    """Character 100 of one source and character 100 of another are unrelated."""
    evidence = [span(100, 300, source_id=OTHER_DOC)]
    assert spans_covered_by(chunk(100, 300), evidence) == frozenset()


def test_one_chunk_can_cover_several_spans():
    evidence = [span(0, 100), span(5000, 5100), span(150, 260)]
    assert spans_covered_by(chunk(0, 300), evidence) == {0, 2}


def test_a_chunk_without_offsets_is_an_error_not_an_irrelevant_chunk():
    """Scoring it as a miss would lower recall for a reason no report could show."""
    with pytest.raises(UnresolvableChunkError, match="re-ingest|Re-ingest"):
        spans_covered_by(chunk(None, None), [span(0, 100)])


# ---------------------------------------------------------------------------
# resolve
# ---------------------------------------------------------------------------


def test_resolve_keeps_rank_order():
    evidence = [span(0, 100), span(1000, 1100)]
    ranking = [chunk(5000, 5500), chunk(1000, 1500), chunk(0, 400), chunk(0, 2000)]
    assert resolve(ranking, evidence) == [frozenset(), {1}, {0}, {0, 1}]


def test_resolve_with_no_evidence_is_all_empty_rather_than_an_error():
    """Unanswerable entries still record what came back; recall is what refuses them."""
    assert resolve([chunk(0, 100), chunk(100, 200)], []) == [frozenset(), frozenset()]


def test_resolve_rejects_a_non_positive_threshold():
    with pytest.raises(ValueError):
        resolve([chunk(0, 100)], [span(0, 100)], min_overlap_chars=0)


def test_evidence_span_rejects_an_empty_or_reversed_range():
    with pytest.raises(ValueError):
        span(100, 100)
    with pytest.raises(ValueError):
        span(200, 100)
