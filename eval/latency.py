# /eval/latency.py
"""p50 / p95 per stage of whole answers — the numbers the latency budget is set against.

`run_eval.py` reports retrieval's stages on every quality run (§4.4) but never calls
the model, so it cannot say how long an *answer* takes. `scripts/latency_cli.py`
does, and this is its arithmetic, kept here so it is tested and shares `percentile`
with `compare.py` rather than growing a second definition of p95.

Imports nothing from `src/`: it takes plain dicts, the shape
`AnswerTimings.fields()` returns and the result file stores.
"""

from collections.abc import Mapping, Sequence

from eval.compare import percentile

# The stages the budget is stated for, in the order an answer runs them. The
# producer's own stages (`history_ms`, `persist_ms`) are absent: the benchmark runs
# the engine without Postgres, and the production log line carries them.
STAGES = (
    "condense_ms",
    "rewrite_ms",
    "embed_ms",
    "search_ms",
    "rerank_ms",
    "retrieve_ms",
    "first_token_ms",
    "generate_ms",
    "verify_ms",
    "ttft_ms",
    "total_ms",
)


def summarize(samples: Sequence[Mapping[str, float | None]]) -> dict[str, dict[str, float]]:
    """`{stage: {"n", "p50", "p95", "max"}}` over the samples that measured it.

    A `None` is skipped rather than counted as 0 — it means no token was produced,
    and averaging "never" in as "instant" would flatter exactly the answers the
    budget exists to catch. A stage no sample measured is left out entirely.
    """
    out: dict[str, dict[str, float]] = {}
    for stage in STAGES:
        values = [v for sample in samples if (v := sample.get(stage)) is not None]
        if not values:
            continue
        out[stage] = {
            "n": len(values),
            "p50": percentile(values, 50),
            "p95": percentile(values, 95),
            "max": max(values),
        }
    return out


def render(summary: Mapping[str, Mapping[str, float]]) -> str:
    """The summary as a fixed-width table, in stage order."""
    lines = [f"  {'stage':<16}{'n':>5}{'p50':>10}{'p95':>10}{'max':>10}   (ms)"]
    for stage, row in summary.items():
        lines.append(
            f"  {stage:<16}{int(row['n']):>5}{row['p50']:>10.0f}{row['p95']:>10.0f}"
            f"{row['max']:>10.0f}"
        )
    return "\n".join(lines)
