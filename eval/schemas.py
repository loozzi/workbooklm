# /eval/schemas.py
"""The two file formats the harness trades in: a dataset entry and a result file.

A module of its own rather than a corner of `run_eval.py`, because `compare.py` reads
result files and must not need what `run_eval.py` imports to produce them — `config`,
a Qdrant client, an embedding model. Comparing two committed JSON files is something
a reviewer does on a laptop with no stack running.

Pydantic with `extra="forbid"` on the dataset side: a misspelt `suport_mode` in a
hand-edited JSONL line would otherwise load as the default and silently change how
that question is scored.
"""

import hashlib
import uuid
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

DATASET_PATH = Path(__file__).resolve().parent / "dataset" / "qa_pairs.jsonl"

AnswerType = Literal["factoid", "multi_hop", "thematic", "unanswerable"]
SupportMode = Literal["any", "all"]

# ---------------------------------------------------------------------------
# Dataset (evaluation.md §3.2)
# ---------------------------------------------------------------------------


class EvidenceSpan(BaseModel):
    """A half-open `[char_start, char_end)` range of one source's canonical text (§3.1)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: uuid.UUID
    char_start: int = Field(ge=0)
    char_end: int
    # Beyond the §3.2 schema: the verbatim text of the span. Loader fixes (the
    # MediaWiki "[edit]" links still in web canonical text) shift offsets, and the
    # quote is what lets every span be re-anchored mechanically afterwards.
    quote: str | None = None

    @model_validator(mode="after")
    def _non_empty(self) -> "EvidenceSpan":
        if self.char_end <= self.char_start:
            raise ValueError(
                f"evidence span [{self.char_start}, {self.char_end}) is empty or reversed"
            )
        return self


class QAPair(BaseModel):
    """One line of `qa_pairs.jsonl`."""

    model_config = ConfigDict(extra="forbid")

    id: str
    question: str
    expected_answer: str
    answer_type: AnswerType
    support_mode: SupportMode
    evidence: list[EvidenceSpan]
    notebook_id: str
    origin: Literal["authored", "promoted"]
    promoted_from_message_id: str | None = None
    tags: list[str] = Field(default_factory=list)
    # §3.1: a cached, derived convenience, never the source of truth. Accepted so a
    # file that carries it still loads; the harness ignores it.
    source_chunk_ids: list[str] | None = None

    @model_validator(mode="after")
    def _evidence_matches_answer_type(self) -> "QAPair":
        """Evidence exists exactly when the question is answerable (§3.5).

        An answerable entry with no spans would be silently excluded from every
        retrieval metric; an unanswerable one with spans would be a labelling
        contradiction. Both are dataset bugs, caught at load.
        """
        answerable = self.answer_type != "unanswerable"
        if answerable and not self.evidence:
            raise ValueError(f"{self.id}: {self.answer_type} entry has no evidence spans")
        if not answerable and self.evidence:
            raise ValueError(f"{self.id}: unanswerable entry carries evidence spans")
        return self

    @property
    def answerable(self) -> bool:
        return self.answer_type != "unanswerable"


def dataset_version(path: Path = DATASET_PATH) -> str:
    """SHA-256 of the dataset file's bytes, in the `corpus_version` format (§8.2).

    Over the raw bytes rather than the parsed entries: a reworded question is a
    different question, and a paired comparison across two wordings compares nothing.
    """
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def load_dataset(path: Path = DATASET_PATH) -> list[QAPair]:
    """Every entry, in file order. Blank lines are allowed; duplicate ids are not."""
    entries: list[QAPair] = []
    for line_number, line in enumerate(path.read_text("utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            entries.append(QAPair.model_validate_json(line))
        except ValueError as exc:
            raise ValueError(f"{path.name}:{line_number}: {exc}") from exc

    ids = [entry.id for entry in entries]
    if duplicates := sorted({i for i in ids if ids.count(i) > 1}):
        # Per-question deltas are keyed by id (§8.1 rule 4); a duplicate would make
        # one of the two rows vanish from every comparison without a trace.
        raise ValueError(f"{path.name}: duplicate entry ids {duplicates}")
    return entries


# ---------------------------------------------------------------------------
# Result file (evaluation.md §8.2)
# ---------------------------------------------------------------------------


class RetrievedChunk(BaseModel):
    """One ranked chunk as the result file records it: where it came from, not its text.

    `covered` is the resolved span indices, so a reader can see *why* a rank counted
    as a hit without re-running resolution against a collection that may be gone.
    """

    source_id: uuid.UUID
    chunk_index: int
    char_start: int | None
    char_end: int | None
    score: float
    covered: list[int]


class QuestionResult(BaseModel):
    """One `per_question` row — what makes a run debuggable (§8.2)."""

    id: str
    answer_type: AnswerType
    support_mode: SupportMode
    origin: Literal["authored", "promoted"]
    # Flat `name -> value` so compare.py can pair any metric without knowing its
    # name. None where a metric does not apply (recall for an `any` entry, anything
    # for an unanswerable one) — absent from the mean, never counted as 0.
    metrics: dict[str, float | None]
    retrieved: list[RetrievedChunk]
    timings_ms: dict[str, float]
    usd: str | None = None


class CostLine(BaseModel):
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    usd: str = "0"


class Cost(BaseModel):
    """The drained `UsageSink` for the run (§7.2): measured, never estimated."""

    pricing_version: str | None = None
    total_usd: str = "0"
    unpriced_calls: int = 0
    by_operation: dict[str, CostLine] = Field(default_factory=dict)


class RunResult(BaseModel):
    run_id: str
    config_name: str
    corpus_version: str
    dataset_version: str
    models: dict[str, str | None]
    # The full EvalConfig as run, so a result file is reproducible on its own.
    config: dict[str, object]
    # A hash of `config` minus its name: two runs with equal hashes are the same
    # experiment, which is what compare.py's determinism gate keys on (§9).
    config_hash: str
    metrics: dict[str, dict[str, object]]
    operational: dict[str, float]
    cost: Cost
    per_question: list[QuestionResult]
