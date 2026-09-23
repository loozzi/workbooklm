# /eval/run_eval.py
"""Run the eval dataset through the retrieval engine and write one result file.

    uv run --project src python -m eval.run_eval                         # default config
    uv run --project src python -m eval.run_eval --config my_config.json
    uv run --project src python -m eval.run_eval --reingest              # rebuild the index

From the repo root, like `eval.corpus`. Needs Qdrant and the embedding provider from
src/.env — nothing else: no API, no Postgres, no queue (`evaluation.md` §7.2). If this
file ever needs one of those, the `rag/` boundary has leaked and the numbers it writes
stop describing the code the API runs.

**What it measures today: retrieval only** (§2 layer 1 — precision, recall, hit, MRR,
nDCG and the retrieval ceiling at each k, plus latency and cost). `GenerationService`
and the judge do not exist yet, so answer correctness, faithfulness and abstention
(§4.2, §4.3) are absent from the result file rather than reported as zeros. The
ceiling is still the first number worth having: it bounds every generation number
that will ever be written next to it (§5).

**The index is cached per chunking config** (§7.3). The frozen corpus is ingested into
a collection whose notebook id is derived from everything that decides what the index
contains — corpus version, chunker, `ChunkConfig`, embedding and sparse models — and
from nothing that only decides how it is searched. Two retrieval configs over one
chunking config therefore share a collection, and a run finds it already filled.
Changing the chunk size, or the corpus, lands in a fresh collection instead of
silently searching a stale one.
"""

import argparse
import asyncio
import hashlib
import json
import sys
import uuid
from collections.abc import Awaitable, Callable, Iterable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal, Protocol

# `rag`, `config` and `services` live under src/, which is not on the path when this
# module is run from the repo root (pytest puts it there through `pythonpath`).
# Inserted before those imports for the same reason `scripts/query_cli.py` does it.
SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pydantic import BaseModel, ConfigDict, Field, model_validator  # noqa: E402
from qdrant_client import models  # noqa: E402

from common.tracing import configure_tracing  # noqa: E402
from config import Settings  # noqa: E402
from eval.compare import percentile  # noqa: E402
from eval.corpus import CORPUS_DIR, Manifest, load_manifest, verify  # noqa: E402
from eval.metrics.resolve import DEFAULT_MIN_OVERLAP_CHARS, resolve  # noqa: E402
from eval.metrics.retrieval import (  # noqa: E402
    hit_at_k,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
    relevance_flags,
)
from eval.schemas import (  # noqa: E402
    DATASET_PATH,
    Cost,
    CostLine,
    QAPair,
    QuestionResult,
    RetrievedChunk,
    RunResult,
    dataset_version,
    load_dataset,
)
from rag.ingestion.chunkers.recursive import RecursiveChunker  # noqa: E402
from rag.ingestion.chunkers.structural import StructuralChunker  # noqa: E402
from rag.ingestion.service import IngestionService  # noqa: E402
from rag.retrieval.embeddings import EmbeddingService, embedding_fingerprint  # noqa: E402
from rag.retrieval.pipeline import RetrievalPipeline  # noqa: E402
from rag.retrieval.query_rewriter import LLMQueryRewriter  # noqa: E402
from rag.retrieval.sparse_encoder import SparseEncoder  # noqa: E402
from rag.retrieval.vector_store import VectorStore  # noqa: E402
from rag.schemas import (  # noqa: E402
    ChatTurn,
    ChunkConfig,
    RetrievalConfig,
    RetrievalResult,
    SourceMetadata,
)
from services.llm.client import LLMClient  # noqa: E402
from services.llm.factory import build_chat_model  # noqa: E402
from services.llm.schemas import LLMUsage  # noqa: E402
from services.llm.usage import ListUsageSink  # noqa: E402

RESULTS_DIR = Path(__file__).resolve().parent / "results"

# Fixed forever, like `corpus.SOURCE_ID_NAMESPACE`: the eval notebook's id derives from
# it, and a new namespace would orphan every cached collection (they would be rebuilt,
# not corrupted — but a full re-ingest is exactly the cost the cache exists to avoid).
EVAL_NOTEBOOK_NAMESPACE = uuid.UUID("5d0f2c8e-7a41-4b8e-9c3e-2f6a1d9b7e54")

# The per-stage timings every row records (§4.4), in the order a reader expects them.
STAGES = ("condense_ms", "rewrite_ms", "embed_ms", "search_ms", "rerank_ms", "total_ms")

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


def _default_retrieval() -> RetrievalConfig:
    """`RetrievalConfig()` with rewriting off.

    Not the bare default, which is HyDE: that spends an LLM call per question and makes
    the baseline depend on a chat model's output. A rewrite is an experiment to measure
    against this, one variable at a time (§8.1), not a default to start from.
    """
    return RetrievalConfig(rewrite_strategy="none")


class EvalConfig(BaseModel):
    """Everything one run varies. Loaded from `--config`, written whole into the result.

    One object rather than flags, so a result file is reproducible from itself: the
    config it records is the config that ran, not a reconstruction from a shell history.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = "default"
    # "auto" is `IngestionService._select_chunker`, i.e. what production does. The two
    # explicit names force one chunker for every source type — the chunking A/B the
    # span-anchored dataset exists to make fair (§3.1).
    chunker: Literal["auto", "recursive", "structural"] = "auto"
    chunk: ChunkConfig = Field(default_factory=ChunkConfig)
    retrieval: RetrievalConfig = Field(default_factory=_default_retrieval)
    min_overlap_chars: int = Field(default=DEFAULT_MIN_OVERLAP_CHARS, gt=0)
    # §4.1: k=5 is what generation receives, k=10 shows reranker headroom.
    ks: list[int] = Field(default_factory=lambda: [5, 10])

    @model_validator(mode="after")
    def _ks_fit_the_ranking(self) -> "EvalConfig":
        if not self.ks or any(k <= 0 for k in self.ks):
            raise ValueError(f"ks must be positive integers, got {self.ks}")
        self.ks = sorted(set(self.ks))
        # precision@k divides by k (§4.1). A pipeline that returns 5 chunks scored at
        # k=10 would lose half its precision to the config, not to retrieval.
        if self.retrieval.final_top_k < self.ks[-1]:
            raise ValueError(
                f"retrieval.final_top_k={self.retrieval.final_top_k} is below the largest "
                f"k={self.ks[-1]}; metrics at that k would be capped by the config"
            )
        return self

    def config_hash(self) -> str:
        """What makes two runs the same experiment: the config, minus its name."""
        body = self.model_dump(mode="json", exclude={"name"})
        return "sha256:" + hashlib.sha256(
            json.dumps(body, sort_keys=True).encode()
        ).hexdigest()


def index_encoders(settings: Settings) -> dict[str, object]:
    """The encoders an eval index was built with — part of its notebook id.

    A function rather than inline in `run`, so `scripts/latency_cli.py` derives the
    same id and times answers against the very index this harness built.
    """
    return {
        "embedding": f"{settings.embedding.provider}/{settings.embedding.model}",
        "embedding_dimension": settings.embedding.dimensions,
        "sparse": settings.sparse_embedding.model,
        "sparse_language": settings.sparse_embedding.language,
        "sparse_disable_stemmer": settings.sparse_embedding.disable_stemmer,
    }


def index_notebook_id(
    dataset_notebook_id: str,
    corpus_version: str,
    config: EvalConfig,
    index_models: dict[str, object],
) -> uuid.UUID:
    """The Qdrant notebook id for this corpus under this chunking and these encoders.

    A UUID because every point is stamped with `notebook_id` under a UUID payload
    index; the dataset's `eval_notebook_001` is a label, not an id Qdrant can hold.
    `retrieval` is left out on purpose — see the module docstring.
    """
    key = {
        "notebook": dataset_notebook_id,
        "corpus_version": corpus_version,
        "chunker": config.chunker,
        "chunk": config.chunk.model_dump(mode="json"),
        "models": index_models,
    }
    return uuid.uuid5(EVAL_NOTEBOOK_NAMESPACE, json.dumps(key, sort_keys=True))


# ---------------------------------------------------------------------------
# Scoring — pure, and what the unit tests drive
# ---------------------------------------------------------------------------


def score_question(entry: QAPair, result: RetrievalResult, config: EvalConfig) -> QuestionResult:
    """One entry's retrieval, resolved against its spans and scored at every k.

    Every row carries the same metric keys; the ones that do not apply are None, not
    0.0. §4.1 keeps `hit` (support_mode `any`) and `recall` (`all`) apart, and an
    unanswerable question has no evidence to be scored against at all (§3.5) — its
    retrieval is judged by abstention once generation exists.
    """
    covered = resolve([s.chunk for s in result.chunks], entry.evidence, config.min_overlap_chars)
    relevance = relevance_flags(covered)
    span_ids = range(len(entry.evidence))

    metrics: dict[str, float | None] = {}
    for k in config.ks:
        if not entry.answerable:
            for name in ("precision", "hit", "recall", "ceiling", "ndcg"):
                metrics[f"{name}_at_{k}"] = None
            continue

        hit = hit_at_k(relevance, k)
        recall = recall_at_k(covered, span_ids, k)
        metrics[f"precision_at_{k}"] = precision_at_k(relevance, k)
        metrics[f"hit_at_{k}"] = hit if entry.support_mode == "any" else None
        metrics[f"recall_at_{k}"] = recall if entry.support_mode == "all" else None
        # §4.1: retrieval "succeeded" — the precondition for a correct answer (§5).
        succeeded = hit == 1.0 if entry.support_mode == "any" else recall == 1.0
        metrics[f"ceiling_at_{k}"] = 1.0 if succeeded else 0.0
        metrics[f"ndcg_at_{k}"] = ndcg_at_k(relevance, k)

    # Over the whole returned ranking, not a k: MRR has no cutoff in §4.1, and the
    # ranking is already bounded by `final_top_k`.
    metrics["reciprocal_rank"] = reciprocal_rank(relevance) if entry.answerable else None

    timings = result.timings
    return QuestionResult(
        id=entry.id,
        answer_type=entry.answer_type,
        support_mode=entry.support_mode,
        origin=entry.origin,
        metrics=metrics,
        retrieved=[
            RetrievedChunk(
                source_id=scored.chunk.source_id,
                chunk_index=scored.chunk.chunk_index,
                char_start=scored.chunk.char_start,
                char_end=scored.chunk.char_end,
                score=scored.score,
                covered=sorted(spans),
            )
            for scored, spans in zip(result.chunks, covered, strict=True)
        ],
        timings_ms={
            "condense_ms": timings.condense_ms,
            "rewrite_ms": timings.rewrite_ms,
            "embed_ms": timings.embed_ms,
            "search_ms": timings.search_ms,
            "rerank_ms": timings.rerank_ms,
            "total_ms": timings.total_ms,
        },
    )


def aggregate(rows: Sequence[QuestionResult]) -> dict[str, object]:
    """Mean of every metric over the rows where it applies, plus the counts behind it.

    `n` is always reported: a stratum mean over 4 questions and one over 40 read the
    same without it, and §8.3 is explicit that they are not the same claim. A metric
    no row applies to is None — a stratum of `all`-mode questions has no hit rate.
    """
    out: dict[str, object] = {
        "n": len(rows),
        "n_answerable": sum(1 for row in rows if row.answer_type != "unanswerable"),
    }
    names = list(dict.fromkeys(name for row in rows for name in row.metrics))
    for name in names:
        values = [v for row in rows if (v := row.metrics.get(name)) is not None]
        # `reciprocal_rank` per question, `mrr` in aggregate — the name §4.1 and §8.2 use.
        key = "mrr" if name == "reciprocal_rank" else name
        out[key] = sum(values) / len(values) if values else None
    return out


def summarize(rows: Sequence[QuestionResult]) -> dict[str, dict[str, object]]:
    """The `metrics` block: overall, authored-only (§3.7), and per answer type (§3.4)."""
    by_type: dict[str, object] = {}
    for answer_type in ("factoid", "multi_hop", "thematic", "unanswerable"):
        stratum = [row for row in rows if row.answer_type == answer_type]
        if stratum:
            by_type[answer_type] = aggregate(stratum)
    return {
        "overall": aggregate(rows),
        "authored_only": aggregate([row for row in rows if row.origin == "authored"]),
        "by_answer_type": by_type,
    }


def operational(rows: Sequence[QuestionResult]) -> dict[str, float]:
    """p50 / p95 of every stage (§4.4) — a quality delta is never read without these."""
    out: dict[str, float] = {}
    for stage in STAGES:
        values = [row.timings_ms[stage] for row in rows]
        name = stage.removesuffix("_ms")
        out[f"p50_{name}_ms"] = percentile(values, 50)
        out[f"p95_{name}_ms"] = percentile(values, 95)
    return out


def _usd(records: Iterable[LLMUsage]) -> Decimal:
    return sum((r.cost_usd for r in records if r.cost_usd is not None), Decimal(0))


def cost(records: Sequence[LLMUsage]) -> Cost:
    """The drained sink, split by operation (§8.2).

    `unpriced_calls` rather than a guess for models absent from the price table: a
    total that silently treats them as free is lower than the bill by an unknown amount.
    """
    lines: dict[str, CostLine] = {}
    for record in records:
        line = lines.setdefault(record.operation, CostLine())
        line.calls += 1
        line.input_tokens += record.input_tokens
        line.output_tokens += record.output_tokens
    for operation, line in lines.items():
        line.usd = str(_usd(r for r in records if r.operation == operation))

    versions = sorted({r.pricing_version for r in records if r.pricing_version})
    return Cost(
        pricing_version=",".join(versions) or None,
        total_usd=str(_usd(records)),
        unpriced_calls=sum(1 for r in records if r.cost_usd is None),
        by_operation=lines,
    )


# ---------------------------------------------------------------------------
# Running the questions
# ---------------------------------------------------------------------------


class Retriever(Protocol):
    """The slice of `RetrievalPipeline` the harness calls; a test passes a fake."""

    async def aretrieve(
        self,
        notebook_id: object,
        query: str,
        config: RetrievalConfig | None = None,
        history: list[ChatTurn] | None = None,
        source_ids: Sequence[uuid.UUID] | None = None,
    ) -> RetrievalResult: ...


async def evaluate(
    entries: Sequence[QAPair],
    make_retriever: Callable[[ListUsageSink], Retriever],
    notebook_id: uuid.UUID,
    config: EvalConfig,
    concurrency: int = 5,
    on_done: Callable[[QuestionResult], Awaitable[None] | None] | None = None,
) -> tuple[list[QuestionResult], list[LLMUsage]]:
    """Every entry through retrieval and scoring, rows returned in dataset order.

    A retriever per question, each around its own `ListUsageSink`, so every row can
    carry its own `usd` (§8.2) — a pipeline is only references, so building one is
    free. Concurrent under a semaphore (§10 budgets for 5), but the output order is
    the dataset's regardless of which question finished first, so two runs of one
    config produce byte-comparable `per_question` lists (§7.3).

    One failed question fails the run: a result file missing a question cannot be
    paired against a baseline (§8.1 rule 4), and a run that "mostly worked" is the
    kind of number that gets compared anyway.
    """
    semaphore = asyncio.Semaphore(concurrency)

    async def one(entry: QAPair) -> tuple[QuestionResult, list[LLMUsage]]:
        async with semaphore:
            sink = ListUsageSink()
            result = await make_retriever(sink).aretrieve(
                notebook_id=notebook_id, query=entry.question, config=config.retrieval
            )
            row = score_question(entry, result, config)
            row.usd = str(_usd(sink.records))
            if on_done is not None:
                maybe = on_done(row)
                if maybe is not None:
                    await maybe
            return row, sink.records

    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(one(entry)) for entry in entries]

    rows = [task.result()[0] for task in tasks]
    records = [record for task in tasks for record in task.result()[1]]
    return rows, records


def check_dataset(entries: Sequence[QAPair], manifest: Manifest) -> str:
    """The one notebook the dataset targets; refuse spans naming unknown sources.

    A span whose `source_id` is not in the manifest can never be covered, so that
    question would score 0 forever and look like a retrieval failure.
    """
    notebooks = sorted({entry.notebook_id for entry in entries})
    if len(notebooks) != 1:
        # The manifest has no notebook → file mapping, so every notebook would get the
        # whole corpus and the ids would distinguish nothing.
        raise SystemExit(f"dataset must target exactly one notebook, found {notebooks}")

    known = {uuid.UUID(file.source_id) for file in manifest.files}
    for entry in entries:
        for span in entry.evidence:
            if span.source_id not in known:
                raise SystemExit(f"{entry.id}: evidence names unknown source {span.source_id}")
    return notebooks[0]


# ---------------------------------------------------------------------------
# Infrastructure: settings, index, pipeline. The only part that needs Docker.
# ---------------------------------------------------------------------------


async def ensure_ingested(
    ingestion: IngestionService,
    vector_store: VectorStore,
    notebook_id: uuid.UUID,
    manifest: Manifest,
    config: EvalConfig,
    reingest: bool,
) -> None:
    """Ingest every corpus file whose points are not in the collection yet.

    Per source rather than per collection: a run killed halfway through ingesting
    leaves a collection that exists but is missing sources, and "the collection
    exists" would then mean "search a partial corpus forever". Re-ingesting a source
    is idempotent (deterministic point ids, D4), so `--reingest` is always safe.
    """
    collection = vector_store.collection_name(notebook_id)
    client = vector_store.client
    exists = await client.collection_exists(collection)

    for file in manifest.files:
        source_id = uuid.UUID(file.source_id)
        if exists and not reingest:
            counted = await client.count(
                collection_name=collection,
                count_filter=models.Filter(
                    must=[
                        models.FieldCondition(
                            key="source_id", match=models.MatchValue(value=str(source_id))
                        )
                    ]
                ),
                exact=True,
            )
            if counted.count > 0:
                continue

        chunker = {
            "auto": None,
            "recursive": RecursiveChunker,
            "structural": StructuralChunker,
        }[config.chunker]
        metadata = SourceMetadata(
            source_id=source_id,
            source_type=file.source_type,
            filename=file.filename,
            # Web only: the web loader resolves links and sets `document.url` from it.
            url=file.url if file.source_type == "web" else None,
        )
        chunks = await ingestion.ingest(
            CORPUS_DIR / file.filename,
            metadata,
            config.chunk,
            notebook_id,
            chunker=chunker(file.source_type) if chunker else None,
        )
        print(f"  ingested {file.filename}: {len(chunks)} chunks", file=sys.stderr)


def render(result: RunResult, ks: Sequence[int]) -> str:
    """The console summary: ceiling first, because it bounds everything else (§5)."""
    k = ks[0]
    columns = [f"ceiling_at_{k}", f"precision_at_{k}", f"hit_at_{k}",
               f"recall_at_{ks[-1]}", "mrr", f"ndcg_at_{k}"]
    strata = {"overall": result.metrics["overall"], **result.metrics["by_answer_type"]}

    def cell(value: object) -> str:
        return f"{value:.3f}" if isinstance(value, float) else "—"

    lines = [f"{'stratum':<14}{'n':>4}  " + "  ".join(f"{c:>14}" for c in columns)]
    for name, block in strata.items():
        assert isinstance(block, dict)
        lines.append(
            f"{name:<14}{block['n']:>4}  " + "  ".join(f"{cell(block.get(c)):>14}" for c in columns)
        )
    op = result.operational
    lines.append(
        f"\nlatency p50/p95 total: {op['p50_total_ms']:.0f} / {op['p95_total_ms']:.0f} ms"
        f"   cost: ${result.cost.total_usd} ({result.cost.unpriced_calls} unpriced calls)"
    )
    return "\n".join(lines)


async def run(args: argparse.Namespace) -> int:
    config = (
        EvalConfig.model_validate_json(Path(args.config).read_text("utf-8"))
        if args.config
        else EvalConfig()
    )
    if config.retrieval.rerank_strategy != "none":
        # Before any ingest: the pipeline would refuse on the first question anyway.
        raise SystemExit("no reranker is implemented yet; set retrieval.rerank_strategy 'none'")

    # A run against a drifted corpus would stamp a corpus_version its documents no
    # longer hash to, and every comparison against it would be quietly meaningless.
    if problems := verify():
        raise SystemExit("eval corpus drifted from its manifest:\n  " + "\n  ".join(problems))
    manifest = load_manifest()
    dataset_path = Path(args.dataset)
    entries = load_dataset(dataset_path)
    dataset_notebook = check_dataset(entries, manifest)

    settings = Settings(_env_file=(SRC / ".env", SRC / ".env.local"))
    # §6/§7.3: temperature 0 everywhere, whatever the .env says. `model_copy` because
    # Settings is frozen; this changes the harness's copy, not the environment.
    settings = settings.model_copy(
        update={"llm": settings.llm.model_copy(update={"temperature": 0.0})}
    )
    # Its own Phoenix project: a run here is dozens of questions against one config,
    # and the reason to look at its traces is to compare two configs — which is a
    # different question from "why was this one answer slow?" and deserves not to be
    # mixed into the API's stream. Off unless tracing.enabled, like everywhere else.
    configure_tracing(settings, service="eval", separate_project=True)

    embedding_service = EmbeddingService(
        provider=settings.embedding.provider,
        model=settings.embedding.model,
        base_url=settings.embedding.base_url,
        api_key=settings.embedding.api_key,
        account_id=settings.embedding.account_id,
        dimensions=settings.embedding.dimensions,
    )
    # Always built, whatever WORKBOOKLM_SPARSE_EMBEDDING__ENABLED says: that setting
    # governs production ingest. The eval index must serve a sparse-leg config too,
    # and points without sparse vectors would make that config silently dense-only.
    sparse_encoder = SparseEncoder(
        model=settings.sparse_embedding.model,
        language=settings.sparse_embedding.language,
        disable_stemmer=settings.sparse_embedding.disable_stemmer,
        cache_dir=settings.sparse_embedding.cache_dir,
    )
    notebook_id = index_notebook_id(
        dataset_notebook, manifest.corpus_version, config, index_encoders(settings)
    )

    uses_llm = config.retrieval.rewrite_strategy != "none"
    chat_model = build_chat_model(settings) if uses_llm else None

    async with VectorStore(
        url=settings.qdrant.url,
        api_key=settings.qdrant.api_key,
        collection_prefix=settings.qdrant.collection_prefix,
        embedding_tag=embedding_fingerprint(
            settings.embedding.provider, settings.embedding.model, settings.embedding.dimensions
        ),
    ) as vector_store:
        print(f"index: {vector_store.collection_name(notebook_id)}", file=sys.stderr)
        ingestion = IngestionService(
            embedding_service=embedding_service,
            vector_store=vector_store,
            embedding_dimension=settings.embedding.dimensions,
            sparse_encoder=sparse_encoder,
        )
        await ensure_ingested(ingestion, vector_store, notebook_id, manifest, config,
                              args.reingest)

        def make_retriever(sink: ListUsageSink) -> RetrievalPipeline:
            rewriter = None
            if chat_model is not None:
                llm = LLMClient(
                    chat_model,
                    provider=settings.llm.provider,
                    model_name=settings.llm.model,
                    sink=sink,
                )
                rewriter = LLMQueryRewriter(llm, config.retrieval.multi_query_count)
            return RetrievalPipeline(
                embedding_service=embedding_service,
                vector_store=vector_store,
                embedding_dimension=settings.embedding.dimensions,
                sparse_encoder=sparse_encoder,
                rewriter=rewriter,
            )

        done = 0

        def progress(row: QuestionResult) -> None:
            nonlocal done
            done += 1
            print(f"\r  {done}/{len(entries)} questions", end="", file=sys.stderr)

        rows, records = await evaluate(
            entries, make_retriever, notebook_id, config, args.concurrency, progress
        )
        print(file=sys.stderr)

    now = datetime.now(UTC)
    result = RunResult(
        run_id=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        config_name=config.name,
        corpus_version=manifest.corpus_version,
        dataset_version=dataset_version(dataset_path),
        models={
            "embedding": settings.embedding.model,
            "sparse": settings.sparse_embedding.model if config.retrieval.sparse_enabled else None,
            "llm": settings.llm.model if uses_llm else None,
            "reranker": None,
            "judge": None,
        },
        config=config.model_dump(mode="json"),
        config_hash=config.config_hash(),
        metrics=summarize(rows),
        operational=operational(rows),
        cost=cost(records),
        per_question=rows,
    )

    output = (
        Path(args.output)
        if args.output
        else RESULTS_DIR / f"{now.strftime('%Y%m%dT%H%M%SZ')}_{config.name}.json"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(result.model_dump_json(indent=2) + "\n", encoding="utf-8")

    print(render(result, config.ks))
    print(f"\nwrote {output}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Score the eval dataset against the retrieval engine.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--config", help="EvalConfig JSON file; the built-in default if unset")
    parser.add_argument("--dataset", default=str(DATASET_PATH), help="qa_pairs JSONL file")
    parser.add_argument("--output", help="result file path; eval/results/<time>_<name>.json")
    parser.add_argument("--concurrency", type=int, default=5, help="questions in flight")
    parser.add_argument(
        "--reingest", action="store_true", help="re-ingest every corpus file into the index"
    )
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
