# /tests/unit/eval/test_latency.py
"""The p50/p95 table behind the latency budget."""

import pytest

from eval.latency import render, summarize


def test_percentiles_per_stage_in_stage_order():
    samples = [{"search_ms": float(v), "total_ms": float(v) * 10} for v in range(1, 101)]

    summary = summarize(samples)

    assert list(summary) == ["search_ms", "total_ms"]
    assert summary["search_ms"]["p50"] == pytest.approx(50.5)
    assert summary["search_ms"]["p95"] == pytest.approx(95.05)
    assert summary["total_ms"]["max"] == 1000.0


def test_no_first_token_is_skipped_not_counted_as_instant():
    samples = [{"ttft_ms": 900.0}, {"ttft_ms": None}, {"ttft_ms": 1100.0}]

    summary = summarize(samples)

    assert summary["ttft_ms"]["n"] == 2
    assert summary["ttft_ms"]["p50"] == pytest.approx(1000.0)


def test_render_has_a_row_per_measured_stage():
    table = render(summarize([{"embed_ms": 12.0}]))

    assert "embed_ms" in table
    assert "search_ms" not in table
