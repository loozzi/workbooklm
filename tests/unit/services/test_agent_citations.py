# /tests/unit/services/test_agent_citations.py
"""The agent's `[n]` numbering, its budgets, and the source list its artifacts add up to.

No agent and no model here: `CitationNumbering` and `collect_sources` are plain
functions of their inputs, and the properties that matter — one number per chunk
across searches, a budget that stops a search, a source list `[n]` can index into —
are all visible without running a tool loop.
"""

import uuid

import tiktoken

from agents.citations import CitationNumbering, NumberedSource, collect_sources
from rag.schemas import Chunk, ScoredChunk

SOURCE = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
ENCODING = tiktoken.get_encoding("cl100k_base")


def scored(chunk_index: int, text: str | None = None) -> ScoredChunk:
    return ScoredChunk(
        chunk=Chunk(
            source_id=SOURCE,
            source_type="text",
            chunk_index=chunk_index,
            text=text if text is not None else f"Passage number {chunk_index}.",
            section_path=[],
        ),
        score=1.0,
        source="rrf",
        dense_vector=[0.1] * 8,
    )


def tokens(chunk: ScoredChunk) -> int:
    return len(ENCODING.encode(chunk.chunk.text))


def numbering(max_searches: int = 3, budget: int = 10_000) -> CitationNumbering:
    return CitationNumbering(max_searches=max_searches, context_token_budget=budget)


def test_a_second_search_continues_the_numbering_and_reuses_a_seen_chunks_number():
    """Two searches must not both start at [1], or the answer's [1] names two chunks."""
    run = numbering()

    first = run.number([scored(0), scored(1)])
    second = run.number([scored(2), scored(0)])

    assert [s.index for s in first] == [1, 2]
    assert [s.index for s in second] == [3, 1]
    assert second[1].chunk.chunk.point_id == first[0].chunk.chunk.point_id


def test_start_search_refuses_past_max_searches_without_counting():
    run = numbering(max_searches=2)

    assert run.start_search() is True
    assert run.start_search() is True
    assert run.start_search() is False
    assert run.searches == 2
    assert run.exhausted is True


def test_a_search_is_cut_at_the_first_chunk_that_does_not_fit():
    """A ranked prefix, whole chunks only: a smaller, lower-ranked chunk is not
    squeezed in past a big one."""
    big, small = scored(1, "word " * 200), scored(2, "tiny")
    first = scored(0)
    run = numbering(budget=tokens(first) + tokens(small))

    numbered = run.number([first, big, small])

    assert [s.index for s in numbered] == [1]


def test_once_the_token_budget_is_spent_a_search_returns_nothing_and_takes_no_number():
    first, second = scored(0), scored(1)
    run = numbering(budget=tokens(first))

    assert [s.index for s in run.number([first])] == [1]
    assert run.exhausted is True
    assert run.start_search() is False
    assert run.number([second]) == []


def test_the_first_passage_of_a_run_is_kept_even_over_budget():
    """As in `GenerationService._fit`: a small budget must not turn a grounded
    answer into "nothing found"."""
    huge = scored(0, "word " * 500)
    run = numbering(budget=10)

    assert [s.index for s in run.number([huge, scored(1)])] == [1]
    assert run.exhausted is True


def test_a_numbered_source_dump_leaves_the_stored_vector_out():
    """The artifact sits in graph state and may land on a span; D46's `exclude=True`
    must hold through the wrapper."""
    source = NumberedSource(index=1, chunk=scored(0))

    assert "dense_vector" not in source.model_dump()["chunk"]
    assert "dense_vector" not in source.model_dump_json()
    # Excluded from dumps, not dropped: the verifier still reads it.
    assert source.chunk.dense_vector == [0.1] * 8


def test_collect_sources_keeps_each_index_once_in_index_order():
    a, b, c = scored(0), scored(1), scored(2)
    artifacts = [
        [NumberedSource(index=2, chunk=b), NumberedSource(index=1, chunk=a)],
        [],
        [NumberedSource(index=3, chunk=c), NumberedSource(index=1, chunk=a)],
    ]

    assert collect_sources(artifacts) == [a, b, c]


def test_collect_sources_stops_at_a_hole_rather_than_shifting_later_numbers():
    """Closing the gap would make every later [n] cite the wrong passage."""
    a, c = scored(0), scored(2)

    sources = collect_sources(
        [[NumberedSource(index=1, chunk=a)], [NumberedSource(index=3, chunk=c)]]
    )

    assert sources == [a]
