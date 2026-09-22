# /tests/unit/services/test_answer_timings.py
"""`AnswerTimings` — the one-answer latency breakdown the producer logs."""

from rag.schemas import StageTimings
from services.answer_timings import AnswerTimings


def test_retrieval_copies_its_stages_and_keeps_the_caller_s_wall_clock():
    timings = AnswerTimings()
    timings.record_retrieval(
        StageTimings(condense_ms=1.0, rewrite_ms=2.0, embed_ms=3.0, search_ms=4.0), 12.0
    )

    assert timings.retrieve_ms == 12.0
    assert (timings.condense_ms, timings.embed_ms, timings.search_ms) == (1.0, 3.0, 4.0)


def test_fields_round_and_keep_none_distinct_from_zero():
    """No first token is not an instant first token."""
    fields = AnswerTimings(search_ms=4.56789).fields()

    assert fields["search_ms"] == 4.6
    assert fields["rerank_ms"] == 0.0
    assert fields["ttft_ms"] is None
    assert fields["first_token_ms"] is None
