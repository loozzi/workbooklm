# /src/services/answer_timings.py

import time
from dataclasses import asdict, dataclass

from rag.schemas import StageTimings


def elapsed_ms(started: float) -> float:
    """Milliseconds since a `time.perf_counter()` reading — a duration, not a clock."""
    return (time.perf_counter() - started) * 1000


@dataclass
class AnswerTimings:
    """One answer's per-stage durations in milliseconds."""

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
        """Every stage, rounded to 0.1 ms — for a log line, a span or a JSON row."""
        return {
            name: None if value is None else round(value, 1)
            for name, value in asdict(self).items()
        }
