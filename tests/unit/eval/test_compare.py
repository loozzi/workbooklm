# /tests/unit/eval/test_compare.py
"""Paired comparison: the refusals, the bootstrap, the verdict rule and the gates.

Each rule here exists to stop a specific wrong conclusion — comparing across corpora,
pairing unrelated questions, calling noise an improvement, missing nondeterminism —
so each test is written as that wrong conclusion failing to happen.

Definitions come from `evaluation.md` §8 and §9.
"""

import json
import uuid

import pytest

from eval.compare import (
    IncomparableRunsError,
    bootstrap_ci,
    compare,
    main,
    paired,
    percentile,
    verdict,
)
from eval.schemas import Cost, QuestionResult, RetrievedChunk, RunResult

DOC = uuid.UUID("00000000-0000-0000-0000-00000000000a")


def row(id: str, precision: float | None, ranking: tuple[int, ...] = (0,)) -> QuestionResult:
    return QuestionResult(
        id=id,
        answer_type="factoid",
        support_mode="any",
        origin="authored",
        metrics={"precision_at_5": precision},
        retrieved=[
            RetrievedChunk(source_id=DOC, chunk_index=i, char_start=0, char_end=1, score=1.0,
                           covered=[])
            for i in ranking
        ],
        timings_ms={"total_ms": 10.0},
    )


def run(
    rows: list[QuestionResult],
    config_hash: str = "sha256:config-a",
    corpus: str = "sha256:corpus",
    dataset: str = "sha256:dataset",
    p95: float = 100.0,
) -> RunResult:
    return RunResult(
        run_id="2026-09-19T00:00:00Z",
        config_name="x",
        corpus_version=corpus,
        dataset_version=dataset,
        models={},
        config={},
        config_hash=config_hash,
        metrics={"overall": {}},
        operational={"p50_total_ms": p95 / 2, "p95_total_ms": p95},
        cost=Cost(),
        per_question=rows,
    )


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------


def test_percentile_interpolates_linearly():
    assert percentile([1.0, 2.0, 3.0, 4.0], 50) == 2.5
    assert percentile([10.0], 95) == 10.0
    assert percentile([0.0, 10.0], 95) == 9.5


def test_bootstrap_of_constant_deltas_is_a_point():
    assert bootstrap_ci([0.1] * 30, resamples=500) == pytest.approx((0.1, 0.1))


def test_bootstrap_is_reproducible_and_brackets_the_mean():
    deltas = [0.0, 0.2, -0.1, 0.3, 0.1, 0.0, 0.2, -0.2, 0.1, 0.4]
    low, high = bootstrap_ci(deltas, resamples=2000, seed=7)
    assert (low, high) == bootstrap_ci(deltas, resamples=2000, seed=7)
    assert low < sum(deltas) / len(deltas) < high


def test_verdict_calls_a_ci_through_zero_no_detected_effect():
    """§8.3: a positive point estimate with a CI spanning zero is not an improvement."""
    assert verdict([0.1, -0.05], ci_low=-0.02, ci_high=0.12) == "no detected effect"
    assert verdict([0.1, 0.05], ci_low=0.01, ci_high=0.12) == "improved"
    assert verdict([-0.1, -0.05], ci_low=-0.12, ci_high=-0.01) == "regressed"
    assert verdict([0.0, 0.0], ci_low=0.0, ci_high=0.0) == "identical"


# ---------------------------------------------------------------------------
# Refusals (§8.1)
# ---------------------------------------------------------------------------


def test_refuses_different_corpora():
    with pytest.raises(IncomparableRunsError, match="corpus_version"):
        compare(run([row("a", 1.0)]), run([row("a", 1.0)], corpus="sha256:other"))


def test_refuses_different_datasets():
    with pytest.raises(IncomparableRunsError, match="dataset_version"):
        compare(run([row("a", 1.0)]), run([row("a", 1.0)], dataset="sha256:other"))


def test_refuses_different_question_sets():
    with pytest.raises(IncomparableRunsError, match="question sets"):
        compare(run([row("a", 1.0), row("b", 1.0)]), run([row("a", 1.0)]))


# ---------------------------------------------------------------------------
# Pairing
# ---------------------------------------------------------------------------


def test_pairs_by_question_id_not_by_position():
    baseline = [row("a", 0.2), row("b", 0.8)]
    candidate = [row("b", 0.9), row("a", 0.1)]
    assert paired(baseline, candidate, "precision_at_5") == [(0.2, 0.1), (0.8, 0.9)]


def test_a_metric_missing_on_either_side_is_left_out_of_the_pair():
    baseline = [row("a", 0.2), row("b", None)]
    candidate = [row("a", 0.4), row("b", 0.9)]
    assert paired(baseline, candidate, "precision_at_5") == [(0.2, 0.4)]


def test_compare_reports_the_mean_paired_delta():
    baseline = run([row(str(i), 0.2) for i in range(20)], config_hash="sha256:a")
    candidate = run([row(str(i), 0.6) for i in range(20)], config_hash="sha256:b")
    [delta] = compare(baseline, candidate, resamples=500).deltas["overall"]
    assert delta.metric == "precision_at_5"
    assert delta.n == 20
    assert delta.delta == pytest.approx(0.4)
    assert delta.verdict == "improved"


# ---------------------------------------------------------------------------
# Gates (§9)
# ---------------------------------------------------------------------------


def gate(comparison, name):
    return next(g for g in comparison.gates if g.name == name)


def test_determinism_fails_when_one_config_ranks_differently():
    """Same metrics, shuffled ranking: still nondeterminism, still a hard failure."""
    baseline = run([row("a", 0.2, ranking=(0, 1))])
    candidate = run([row("a", 0.2, ranking=(1, 0))])
    comparison = compare(baseline, candidate, resamples=100)
    assert gate(comparison, "determinism").status == "fail"
    assert comparison.hard_failure


def test_determinism_passes_for_identical_runs_and_is_skipped_across_configs():
    same = compare(run([row("a", 0.2)]), run([row("a", 0.2)]), resamples=100)
    assert gate(same, "determinism").status == "pass"

    different = compare(
        run([row("a", 0.2)]), run([row("a", 0.4)], config_hash="sha256:b"), resamples=100
    )
    assert gate(different, "determinism").status == "not measured"
    assert not different.hard_failure


def test_generation_gates_are_not_measured_rather_than_passed():
    """No generation yet: a gate that says "pass" about an unmeasured thing is a lie."""
    comparison = compare(run([row("a", 0.2)]), run([row("a", 0.2)]), resamples=100)
    assert gate(comparison, "faithfulness").status == "not measured"
    assert gate(comparison, "fabrication").status == "not measured"


def test_precision_gate_needs_both_a_big_drop_and_a_ci_excluding_zero():
    n = 40
    baseline = run([row(str(i), 0.6) for i in range(n)], config_hash="sha256:a")
    consistent_drop = run([row(str(i), 0.5) for i in range(n)], config_hash="sha256:b")
    assert gate(compare(baseline, consistent_drop, resamples=500), "precision@5").status == "fail"

    # Mean drop 0.05, but half the questions improved: the CI spans zero -> noise.
    noisy = run(
        [row(str(i), 1.0 if i % 2 else 0.1) for i in range(n)], config_hash="sha256:b"
    )
    assert gate(compare(baseline, noisy, resamples=500), "precision@5").status == "pass"


def test_latency_gate_flags_a_p95_rise_over_a_quarter():
    rows = [row("a", 0.2)]
    slow = compare(run(rows), run(rows, config_hash="sha256:b", p95=130.0), resamples=100)
    assert gate(slow, "latency p95").status == "fail"
    assert not slow.hard_failure  # soft
    fine = compare(run(rows), run(rows, config_hash="sha256:b", p95=120.0), resamples=100)
    assert gate(fine, "latency p95").status == "pass"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def write(tmp_path, name, result: RunResult):
    path = tmp_path / name
    path.write_text(result.model_dump_json(), encoding="utf-8")
    return str(path)


def test_cli_exit_codes(tmp_path, capsys):
    base = write(tmp_path, "base.json", run([row("a", 0.2)]))
    other_corpus = write(tmp_path, "c.json", run([row("a", 0.2)], corpus="sha256:x"))
    nondeterministic = write(tmp_path, "n.json", run([row("a", 0.2, ranking=(3,))]))
    fine = write(tmp_path, "f.json", run([row("a", 0.3)], config_hash="sha256:b"))

    assert main([base, other_corpus]) == 2
    assert main([base, nondeterministic, "--resamples", "100"]) == 1
    out_json = tmp_path / "cmp.json"
    assert main([base, fine, "--resamples", "100", "--json", str(out_json)]) == 0
    assert json.loads(out_json.read_text())["deltas"]["overall"][0]["metric"] == "precision_at_5"
    assert "[gates]" in capsys.readouterr().out
