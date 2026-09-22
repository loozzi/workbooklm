# /src/services/answer_timings.py
"""Where the seconds of one chat answer went, stage by stage (the latency budget).

`StageTimings` (rag/schemas.py) already measures retrieval, and eval reports it; what
it cannot see is everything around retrieval that a user also waits for — reading
the conversation, the model's first token, the rest of the stream, the citation
scores, the database write. This is that whole-answer view, filled in by two hands:
the engine records retrieval and generation (`services/rag_answers.py`), the
producer records the conversation read, the write and the totals
(`services/chat_answers.py`), and the producer logs it once per answer as
`chat.answer.timings`.

A plain dataclass carried on `AnswerRun` rather than spans read back from Phoenix:
the budget has to be measurable with tracing off — in a log line, and in
`scripts/latency_cli.py`, which runs the same engine with no Phoenix at all.

**The stages overlap, so they do not add up to `total_ms`.** Verification starts
during the stream and the answer is written while the last scores are still in
flight (see `build_producer`), and both of those are the point. `total_ms` is the
wall clock of the run; the rest say which stage to cut.

The rule `StageTimings` follows holds here too: a stage that did not run is 0.0,
not absent. The two exceptions are `first_token_ms` and `ttft_ms`, which are `None`
when no token was produced at all — 0.0 there would read as "instant", which is the
opposite of an answer that never started.
"""

import time
from dataclasses import asdict, dataclass

from rag.schemas import StageTimings


def elapsed_ms(started: float) -> float:
    """Milliseconds since a `time.perf_counter()` reading — a duration, not a clock."""
    return (time.perf_counter() - started) * 1000


@dataclass
class AnswerTimings:
    """One answer's per-stage durations in milliseconds.

    Attributes:
        history_ms: Reading the conversation from Postgres, before retrieval.
        retrieve_ms: Retrieval as a whole, wall clock. The five below are its parts;
            the gap between their sum and this is the pipeline's own overhead.
        condense_ms / rewrite_ms / embed_ms / search_ms / rerank_ms: Copied from
            `StageTimings` — see there.
        first_token_ms: From the generation call to its first token: the model's
            time to first token, prompt processing included.
        generate_ms: From the generation call to the text being final (the first
            citation or `status: verifying`, or the end of the stream).
        verify_ms: From the text being final to the last citation score. Overlaps
            `persist_ms`: the answer is saved while scores are still landing.
        persist_ms: Writing the answer (and the title) and announcing `answered`.
        ttft_ms: From the start of the run to the first token leaving it — the
            number a user feels, and the one the budget targets first.
        total_ms: The whole run, to just before `done`.
    """

    history_ms: float = 0.0
    retrieve_ms: float = 0.0
    condense_ms: float = 0.0
    rewrite_ms: float = 0.0
    embed_ms: float = 0.0
    search_ms: float = 0.0
    rerank_ms: float = 0.0
    first_token_ms: float | None = None
    generate_ms: float = 0.0
    verify_ms: float = 0.0
    persist_ms: float = 0.0
    ttft_ms: float | None = None
    total_ms: float = 0.0

    def record_retrieval(self, stages: StageTimings, wall_ms: float) -> None:
        """Take retrieval's own breakdown plus the wall clock the caller measured."""
        self.retrieve_ms = wall_ms
        self.condense_ms = stages.condense_ms
        self.rewrite_ms = stages.rewrite_ms
        self.embed_ms = stages.embed_ms
        self.search_ms = stages.search_ms
        self.rerank_ms = stages.rerank_ms

    def fields(self) -> dict[str, float | None]:
        """Every stage, rounded to 0.1 ms — for a log line, a span or a JSON row.

        Rounded because a log line of fifteen-digit floats is unreadable and the
        clocks behind these numbers are not that precise anyway.
        """
        return {
            name: None if value is None else round(value, 1)
            for name, value in asdict(self).items()
        }
