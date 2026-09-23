# /eval/compare.py
"""Paired comparison of two result files, with bootstrap CIs and the regression gates.

    uv run --project src python -m eval.compare eval/results/baseline.json eval/results/new.json

Exit status: 0 when no hard gate fails (soft failures are printed, and need a written
justification in the PR — §9), 1 when a hard gate fails, 2 when the two files cannot
be compared at all.

Three rules from `evaluation.md` §8 are enforced here rather than trusted to the reader:

- **Same corpus, same dataset** (§8.1 rule 2). Two runs over different `corpus_version`s
  or `dataset_version`s measure different things; the comparison is refused, not
  annotated with a warning someone scrolls past.
- **Paired** (§8.1 rule 4). Each question is its own control: the delta is taken per
  question, then averaged. Both files must hold the identical question set.
- **Honest significance** (§8.3). The 95% CI of the mean paired delta comes from 10,000
  bootstrap resamples of the per-question deltas. A CI that includes zero is reported
  as "no detected effect" — never as an improvement, however good the point estimate
  looks at n ≈ 100.

Reads result files only, and imports nothing from `src/`, so it runs on two committed
JSON files with no stack, no .env and no model.
"""

import argparse
import json
import random
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from eval.schemas import QuestionResult, RunResult

BOOTSTRAP_RESAMPLES = 10_000
CONFIDENCE = 0.95
# Fixed so re-running a comparison prints the same interval. A seed only chooses which
# resamples are drawn; with 10,000 of them the interval moves in the third decimal.
BOOTSTRAP_SEED = 0

# §9 thresholds.
FAITHFULNESS_MAX_DROP = 0.02
FABRICATION_MAX_RATE = 0.10
PRECISION_MAX_DROP = 0.03
LATENCY_MAX_RISE = 0.25
PRECISION_GATE_METRIC = "precision_at_5"

Verdict = Literal["improved", "regressed", "no detected effect", "identical"]


class IncomparableRunsError(ValueError):
    """The two result files do not describe the same experiment setup (§8.1)."""


class MetricDelta(BaseModel):
    metric: str
    n: int
    baseline: float
    candidate: float
    delta: float
    ci_low: float
    ci_high: float
    verdict: Verdict


class Gate(BaseModel):
    name: str
    level: Literal["hard", "soft"]
    status: Literal["pass", "fail", "not measured"]
    detail: str


class Comparison(BaseModel):
    baseline: str
    candidate: str
    same_config: bool
    deltas: dict[str, list[MetricDelta]]
    operational: dict[str, dict[str, float | None]]
    cost_usd: dict[str, str]
    gates: list[Gate]

    @property
    def hard_failure(self) -> bool:
        return any(g.level == "hard" and g.status == "fail" for g in self.gates)


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------


def percentile(values: Sequence[float], q: float) -> float:
    """Linear-interpolated percentile, `q` in [0, 100]; the method numpy defaults to."""
    if not values:
        raise ValueError("percentile of no values")
    ordered = sorted(values)
    position = (len(ordered) - 1) * q / 100
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def bootstrap_ci(
    deltas: Sequence[float],
    resamples: int = BOOTSTRAP_RESAMPLES,
    confidence: float = CONFIDENCE,
    seed: int = BOOTSTRAP_SEED,
) -> tuple[float, float]:
    """Percentile-bootstrap CI of the mean of `deltas` (§8.3).

    Resamples *questions*, keeping each question's delta whole — that is what makes it
    a paired interval. Two independent intervals, one per run, would ignore that the
    same hard question is hard for both configs, and come out roughly twice as wide.

    A fresh `Random(seed)` per call rather than the module-level generator, so the
    interval for one metric does not depend on how many metrics were compared first.
    """
    if not deltas:
        raise ValueError("bootstrap_ci needs at least one delta")
    if not 0 < confidence < 1:
        raise ValueError(f"confidence must be in (0, 1), got {confidence}")
    rng = random.Random(seed)
    n = len(deltas)
    means = [sum(rng.choices(deltas, k=n)) / n for _ in range(resamples)]
    tail = (1 - confidence) / 2 * 100
    return percentile(means, tail), percentile(means, 100 - tail)


def verdict(deltas: Sequence[float], ci_low: float, ci_high: float) -> Verdict:
    """§8.3's reporting rule. Every metric compared here is higher-is-better."""
    if all(d == 0 for d in deltas):
        return "identical"
    if ci_low > 0:
        return "improved"
    if ci_high < 0:
        return "regressed"
    return "no detected effect"


# ---------------------------------------------------------------------------
# Pairing
# ---------------------------------------------------------------------------


def check_comparable(baseline: RunResult, candidate: RunResult) -> None:
    """Refuse the comparison when §8.1 rules 2 and 4 do not hold."""
    if baseline.corpus_version != candidate.corpus_version:
        raise IncomparableRunsError(
            f"corpus_version differs: {baseline.corpus_version} vs {candidate.corpus_version}"
        )
    if baseline.dataset_version != candidate.dataset_version:
        raise IncomparableRunsError(
            f"dataset_version differs: {baseline.dataset_version} vs "
            f"{candidate.dataset_version}"
        )
    base_ids = {row.id for row in baseline.per_question}
    cand_ids = {row.id for row in candidate.per_question}
    if base_ids != cand_ids:
        # Cannot happen with equal dataset versions unless a run was cut short or
        # edited by hand — either way the pairing would be over a different set.
        only_base = sorted(base_ids - cand_ids)[:5]
        only_cand = sorted(cand_ids - base_ids)[:5]
        raise IncomparableRunsError(
            f"question sets differ (only in baseline: {only_base}, "
            f"only in candidate: {only_cand})"
        )


def paired(
    baseline: Sequence[QuestionResult],
    candidate: Sequence[QuestionResult],
    metric: str,
) -> list[tuple[float, float]]:
    """`(baseline, candidate)` per question where the metric applies in both runs.

    Keyed by question id, never by position: the two files may list questions in
    different orders, and a positional zip would pair unrelated questions silently.
    """
    by_id = {row.id: row for row in candidate}
    pairs: list[tuple[float, float]] = []
    for row in baseline:
        other = by_id.get(row.id)
        if other is None:
            continue
        a, b = row.metrics.get(metric), other.metrics.get(metric)
        if a is not None and b is not None:
            pairs.append((a, b))
    return pairs


def compare_metrics(
    baseline: Sequence[QuestionResult],
    candidate: Sequence[QuestionResult],
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> list[MetricDelta]:
    """A `MetricDelta` for every metric that applies to at least one paired question."""
    names = list(dict.fromkeys(name for row in baseline for name in row.metrics))
    out: list[MetricDelta] = []
    for name in names:
        pairs = paired(baseline, candidate, name)
        if not pairs:
            continue
        deltas = [b - a for a, b in pairs]
        low, high = bootstrap_ci(deltas, resamples=resamples, seed=seed)
        n = len(pairs)
        out.append(
            MetricDelta(
                # `reciprocal_rank` averaged is MRR, the name the report uses (§4.1).
                metric="mrr" if name == "reciprocal_rank" else name,
                n=n,
                baseline=sum(a for a, _ in pairs) / n,
                candidate=sum(b for _, b in pairs) / n,
                delta=sum(deltas) / n,
                ci_low=low,
                ci_high=high,
                verdict=verdict(deltas, low, high),
            )
        )
    return out


# ---------------------------------------------------------------------------
# Gates (§9)
# ---------------------------------------------------------------------------


def _ranking(row: QuestionResult) -> list[tuple[str, int]]:
    return [(str(chunk.source_id), chunk.chunk_index) for chunk in row.retrieved]


def determinism_gate(baseline: RunResult, candidate: RunResult) -> Gate:
    """Hard: two runs of one config must retrieve identically (§7.3, §9).

    Only meaningful when the configs are equal; for two different configs a difference
    is the point of the experiment. Checks the rankings as well as the metrics: a
    shuffle among irrelevant chunks leaves every metric equal and is still
    nondeterminism that will surface in the next comparison as noise.
    """
    if baseline.config_hash != candidate.config_hash:
        return Gate(name="determinism", level="hard", status="not measured",
                    detail="configs differ; determinism needs two runs of one config")
    by_id = {row.id: row for row in candidate.per_question}
    metric_diffs = [r.id for r in baseline.per_question if r.metrics != by_id[r.id].metrics]
    rank_diffs = [
        r.id for r in baseline.per_question if _ranking(r) != _ranking(by_id[r.id])
    ]
    if metric_diffs or rank_diffs:
        return Gate(
            name="determinism", level="hard", status="fail",
            detail=f"{len(metric_diffs)} questions changed metrics, {len(rank_diffs)} changed "
            f"ranking under an identical config (e.g. {(metric_diffs or rank_diffs)[:3]}); "
            "find the nondeterminism before trusting any comparison",
        )
    return Gate(name="determinism", level="hard", status="pass",
                detail="identical config retrieved identically")


def _overall(result: RunResult, name: str) -> float | None:
    value = result.metrics.get("overall", {}).get(name)
    return value if isinstance(value, int | float) else None


def faithfulness_gate(baseline: RunResult, candidate: RunResult) -> Gate:
    a = _overall(baseline, "citation_faithfulness")
    b = _overall(candidate, "citation_faithfulness")
    if a is None or b is None:
        return Gate(name="faithfulness", level="hard", status="not measured",
                    detail="no citation_faithfulness in both runs (generation not evaluated)")
    failed = a - b > FAITHFULNESS_MAX_DROP
    return Gate(name="faithfulness", level="hard", status="fail" if failed else "pass",
                detail=f"{a:.3f} -> {b:.3f} (block on a drop > {FAITHFULNESS_MAX_DROP})")


def fabrication_gate(candidate: RunResult) -> Gate:
    rate = _overall(candidate, "fabrication_rate")
    if rate is None:
        return Gate(name="fabrication", level="hard", status="not measured",
                    detail="no fabrication_rate in the candidate (abstention not evaluated)")
    failed = rate > FABRICATION_MAX_RATE
    return Gate(name="fabrication", level="hard", status="fail" if failed else "pass",
                detail=f"{rate:.3f} (block above {FABRICATION_MAX_RATE})")


def precision_gate(deltas: Sequence[MetricDelta]) -> Gate:
    """Soft: precision@5 drops by more than 0.03 *and* the CI excludes zero.

    Both conditions: a 0.04 drop whose interval spans zero is noise at this sample
    size (§8.3), and demanding a justification for noise teaches people to ignore gates.
    """
    delta = next((d for d in deltas if d.metric == PRECISION_GATE_METRIC), None)
    if delta is None:
        return Gate(name="precision@5", level="soft", status="not measured",
                    detail=f"no {PRECISION_GATE_METRIC} in both runs")
    failed = delta.delta < -PRECISION_MAX_DROP and delta.ci_high < 0
    return Gate(
        name="precision@5", level="soft", status="fail" if failed else "pass",
        detail=f"delta {delta.delta:+.3f}, 95% CI [{delta.ci_low:+.3f}, {delta.ci_high:+.3f}]",
    )


def latency_gate(baseline: RunResult, candidate: RunResult) -> Gate:
    a = baseline.operational.get("p95_total_ms")
    b = candidate.operational.get("p95_total_ms")
    if not a or b is None:
        return Gate(name="latency p95", level="soft", status="not measured",
                    detail="no p95_total_ms in both runs")
    rise = b / a - 1
    return Gate(
        name="latency p95", level="soft",
        status="fail" if rise > LATENCY_MAX_RISE else "pass",
        detail=f"{a:.0f} -> {b:.0f} ms ({rise:+.0%}; justify above +{LATENCY_MAX_RISE:.0%})",
    )


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


def compare(
    baseline: RunResult,
    candidate: RunResult,
    baseline_name: str = "baseline",
    candidate_name: str = "candidate",
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = BOOTSTRAP_SEED,
) -> Comparison:
    """The whole comparison: per-stratum paired deltas, cost and latency, and gates.

    Raises:
        IncomparableRunsError: If the runs do not share a corpus, a dataset and a
            question set.
    """
    check_comparable(baseline, candidate)

    strata: dict[str, list[MetricDelta]] = {
        "overall": compare_metrics(baseline.per_question, candidate.per_question,
                                   resamples, seed)
    }
    for answer_type in ("factoid", "multi_hop", "thematic"):
        base_rows = [r for r in baseline.per_question if r.answer_type == answer_type]
        cand_rows = [r for r in candidate.per_question if r.answer_type == answer_type]
        if base_rows:
            strata[answer_type] = compare_metrics(base_rows, cand_rows, resamples, seed)

    keys = list(dict.fromkeys([*baseline.operational, *candidate.operational]))
    operational = {
        key: {"baseline": baseline.operational.get(key),
              "candidate": candidate.operational.get(key)}
        for key in keys
    }

    return Comparison(
        baseline=baseline_name,
        candidate=candidate_name,
        same_config=baseline.config_hash == candidate.config_hash,
        deltas=strata,
        operational=operational,
        cost_usd={"baseline": baseline.cost.total_usd, "candidate": candidate.cost.total_usd},
        gates=[
            determinism_gate(baseline, candidate),
            faithfulness_gate(baseline, candidate),
            fabrication_gate(candidate),
            precision_gate(strata["overall"]),
            latency_gate(baseline, candidate),
        ],
    )


def render(comparison: Comparison) -> str:
    lines = [f"{comparison.baseline}  ->  {comparison.candidate}"]
    if comparison.same_config:
        lines.append("(identical config: this is a determinism check)")
    for stratum, deltas in comparison.deltas.items():
        lines.append(f"\n[{stratum}]")
        lines.append(
            f"  {'metric':<16}{'n':>4}{'base':>9}{'cand':>9}{'delta':>9}"
            f"{'95% CI':>20}  verdict"
        )
        for d in deltas:
            ci = f"[{d.ci_low:+.3f}, {d.ci_high:+.3f}]"
            lines.append(
                f"  {d.metric:<16}{d.n:>4}{d.baseline:>9.3f}{d.candidate:>9.3f}"
                f"{d.delta:>+9.3f}{ci:>20}  {d.verdict}"
            )

    lines.append("\n[operational]  (§8.1 rule 5: quality is never read without these)")
    # p95_embed_ms is absent from runs written before the stage was split out of
    # search; `.get` below skips it there, and p95_search_ms is then not comparable
    # across the two (the older one includes the embedding).
    for key in (
        "p50_total_ms", "p95_total_ms", "p95_embed_ms", "p95_search_ms", "p95_rewrite_ms"
    ):
        values = comparison.operational.get(key)
        if values:
            base, cand = values["baseline"], values["candidate"]
            lines.append(f"  {key:<16}{base or 0:>9.0f}{cand or 0:>9.0f}")
    lines.append(
        f"  {'cost_usd':<16}{comparison.cost_usd['baseline']:>9}"
        f"{comparison.cost_usd['candidate']:>9}"
    )

    lines.append("\n[gates]  (§9)")
    for gate in comparison.gates:
        lines.append(f"  {gate.level:<5} {gate.name:<14} {gate.status.upper():<13} {gate.detail}")
    return "\n".join(lines)


def load_result(path: Path) -> RunResult:
    return RunResult.model_validate_json(path.read_text("utf-8"))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Paired comparison of two eval result files (evaluation.md §8.3, §9).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("baseline", type=Path, help="result file to compare against")
    parser.add_argument("candidate", type=Path, help="result file under test")
    parser.add_argument("--resamples", type=int, default=BOOTSTRAP_RESAMPLES)
    parser.add_argument("--seed", type=int, default=BOOTSTRAP_SEED)
    parser.add_argument("--json", type=Path, help="also write the comparison as JSON here")
    args = parser.parse_args(argv)

    try:
        comparison = compare(
            load_result(args.baseline),
            load_result(args.candidate),
            baseline_name=args.baseline.name,
            candidate_name=args.candidate.name,
            resamples=args.resamples,
            seed=args.seed,
        )
    except IncomparableRunsError as exc:
        print(f"refusing to compare: {exc}", file=sys.stderr)
        return 2

    print(render(comparison))
    if args.json:
        args.json.write_text(
            json.dumps(comparison.model_dump(mode="json"), indent=2) + "\n", encoding="utf-8"
        )
    return 1 if comparison.hard_failure else 0


if __name__ == "__main__":
    raise SystemExit(main())
