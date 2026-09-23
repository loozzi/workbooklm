# /scripts/latency_cli.py
"""Time whole answers — retrieval through the last citation score — and print p50/p95.

The measurement behind the latency budget (docs/architecture.md D40). Each question
goes through `RagAnswerEngine.answer`, built by the same `_build_answer_engine` the
API calls, so what is timed is the production path with the current `src/.env`:
the same provider, model, rewrite strategy, verifier and embedder. Only the parts
around the engine are missing — the Postgres history read, the answer write, the
Redis stream — and the production log line `chat.answer.timings` carries those.

By default it answers questions from the eval dataset against the eval index
(`eval/run_eval.py` builds it; run that once first), because those questions have
answers in that corpus. Timing questions a notebook cannot answer measures an
abstention, which skips generation entirely and reports a flattering number.

    cd src && uv run python ../scripts/latency_cli.py --limit 30 --label baseline
    cd src && uv run python ../scripts/latency_cli.py --follow-ups          # condense too
    cd src && uv run python ../scripts/latency_cli.py --notebook-id <uuid> \\
        --questions my_questions.txt

Every question is a real, billed model call. The result — summary plus per-question
timings — is written to `eval/results/latency_<timestamp>_<label>.json`.
"""

import argparse
import asyncio
import json
import random
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
ROOT = SRC.parent
for path in (SRC, ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from api.app import _build_answer_engine  # noqa: E402
from config import Settings  # noqa: E402
from eval.corpus import load_manifest  # noqa: E402
from eval.latency import render, summarize  # noqa: E402
from eval.run_eval import RESULTS_DIR, EvalConfig, index_encoders, index_notebook_id  # noqa: E402
from eval.schemas import DATASET_PATH, load_dataset  # noqa: E402
from rag.retrieval.embeddings import embedding_fingerprint  # noqa: E402
from rag.retrieval.vector_store import VectorStore  # noqa: E402
from rag.schemas import ChatTurn  # noqa: E402
from services.answer_timings import elapsed_ms  # noqa: E402
from services.chat_answers import AnswerRun  # noqa: E402
from services.chat_stream import EVENT_TOKEN  # noqa: E402
from services.rag_answers import RagAnswerEngine  # noqa: E402


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--notebook-id",
        type=uuid.UUID,
        help="a real notebook to query (needs --questions); default: the eval index",
    )
    parser.add_argument(
        "--questions",
        type=Path,
        help="one question per line; default: questions from the eval dataset",
    )
    parser.add_argument("--limit", type=int, default=30, help="questions to time (default 30)")
    parser.add_argument(
        "--warmup",
        type=int,
        default=2,
        help="answers run first and left out of the statistics (default 2): the first "
        "call pays for connection pools and model loading, which no user pays twice",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=1,
        help="answers in flight at once (default 1: latency with no load)",
    )
    parser.add_argument(
        "--follow-ups",
        action="store_true",
        help="ask each question after the previous one, so every answer condenses "
        "history first — what the second question of a real chat costs",
    )
    parser.add_argument("--label", default="default", help="name in the result filename")
    parser.add_argument("--seed", type=int, default=0, help="which dataset questions (default 0)")
    return parser.parse_args(argv)


def eval_questions(settings: Settings, limit: int, seed: int) -> tuple[uuid.UUID, list[str]]:
    """The eval index's notebook id, and a fixed sample of the dataset's questions.

    A seeded sample rather than the first `limit` lines: the dataset is grouped by
    source, and the first thirty would time thirty questions about two documents.
    """
    entries = load_dataset(DATASET_PATH)
    manifest = load_manifest()
    notebook_id = index_notebook_id(
        entries[0].notebook_id, manifest.corpus_version, EvalConfig(), index_encoders(settings)
    )
    sample = random.Random(seed).sample(entries, min(limit, len(entries)))
    return notebook_id, [entry.question for entry in sample]


async def time_answer(
    engine: RagAnswerEngine,
    notebook_id: uuid.UUID,
    question: str,
    history: list[ChatTurn],
) -> dict:
    """One answer, timed the way the producer times it: ttft and total from here."""
    run = AnswerRun()
    started = time.perf_counter()
    pieces: list[str] = []
    async for event, data in engine.answer(
        question, notebook_id=notebook_id, history=history, run=run
    ):
        if event == EVENT_TOKEN:
            pieces.append(str(data.get("text", "")))
            if run.timings.ttft_ms is None:
                run.timings.ttft_ms = elapsed_ms(started)
    run.timings.total_ms = elapsed_ms(started)
    return {
        "question": question,
        "answer": "".join(pieces).strip(),
        "chunks": len(run.retrieved_chunks or []),
        "llm_calls": [record.operation for record in run.usage.records],
        "timings": run.timings.fields(),
    }


async def run(args: argparse.Namespace) -> int:
    settings = Settings(_env_file=(SRC / ".env", SRC / ".env.local"))

    if args.notebook_id is not None:
        if args.questions is None:
            raise SystemExit("--notebook-id needs --questions: eval questions fit the eval index")
        notebook_id = args.notebook_id
        lines = args.questions.read_text("utf-8").splitlines()
        questions = [line.strip() for line in lines if line.strip()][: args.limit + args.warmup]
    else:
        notebook_id, questions = eval_questions(settings, args.limit + args.warmup, args.seed)
    if args.follow_ups and args.concurrency != 1:
        raise SystemExit("--follow-ups chains answers; it needs --concurrency 1")
    if len(questions) <= args.warmup:
        raise SystemExit(f"{len(questions)} question(s) is not more than --warmup {args.warmup}")

    async with VectorStore(
        url=settings.qdrant.url,
        api_key=settings.qdrant.api_key,
        collection_prefix=settings.qdrant.collection_prefix,
        embedding_tag=embedding_fingerprint(
            settings.embedding.provider, settings.embedding.model, settings.embedding.dimensions
        ),
    ) as vector_store:
        collection = vector_store.collection_name(notebook_id)
        if not await vector_store.client.collection_exists(collection):
            raise SystemExit(
                f"{collection} does not exist. For the eval index, run eval/run_eval.py once "
                "with this embedding; for a notebook, re-embed it (scripts/reembed_cli.py)."
            )
        engine = _build_answer_engine(settings, vector_store)
        if not isinstance(engine, RagAnswerEngine):
            # The placeholder echoes; timing it would publish a budget for an echo.
            raise SystemExit("no chat model could be built — check WORKBOOKLM_LLM__*")

        print(
            f"llm {settings.llm.provider}/{settings.llm.model} | embedding "
            f"{settings.embedding.provider}/{settings.embedding.model} | rewrite "
            f"{settings.inference.rewrite_strategy} | verify "
            f"{settings.inference.verify_citations} | {collection}",
            file=sys.stderr,
        )

        semaphore = asyncio.Semaphore(args.concurrency)
        previous: dict | None = None

        async def one(index: int, question: str) -> dict:
            nonlocal previous
            async with semaphore:
                # Follow-ups are chained, so they only make sense one at a time.
                history = (
                    [
                        ChatTurn(role="user", content=previous["question"]),
                        ChatTurn(role="assistant", content=previous["answer"]),
                    ]
                    if args.follow_ups and previous is not None
                    else []
                )
                try:
                    sample = await time_answer(engine, notebook_id, question, history)
                except Exception as exc:  # noqa: BLE001 - one failure must not end the run
                    print(f"  {index:>3}  FAILED  {type(exc).__name__}: {exc}", file=sys.stderr)
                    return {"question": question, "error": f"{type(exc).__name__}: {exc}"}
                previous = sample
                t = sample["timings"]
                print(
                    f"  {index:>3}  ttft {t['ttft_ms'] or 0:>6.0f}  total {t['total_ms']:>6.0f}"
                    f"  ms  {question[:60]}",
                    file=sys.stderr,
                )
                return sample

        for i, question in enumerate(questions[: args.warmup], start=1):
            await one(i, question)
        timed = await asyncio.gather(
            *(
                one(i, q)
                for i, q in enumerate(questions[args.warmup :], start=args.warmup + 1)
            )
        )

    measured = [sample for sample in timed if "timings" in sample]
    summary = summarize([sample["timings"] for sample in measured])
    print(f"\n{len(measured)} answered, {len(timed) - len(measured)} failed\n")
    print(render(summary))

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / f"latency_{stamp}_{args.label}.json"
    out.write_text(
        json.dumps(
            {
                "run_id": stamp,
                "label": args.label,
                "notebook_id": str(notebook_id),
                "collection": collection,
                "llm": f"{settings.llm.provider}/{settings.llm.model}",
                "embedding": f"{settings.embedding.provider}/{settings.embedding.model}",
                "inference": settings.inference.model_dump(mode="json"),
                "warmup": args.warmup,
                "concurrency": args.concurrency,
                "follow_ups": args.follow_ups,
                "failed": len(timed) - len(measured),
                "summary": summary,
                # The answer text is left out: it is long, and the question plus the
                # timings are what a later reader needs to re-run the slow ones.
                "per_question": [
                    {key: value for key, value in sample.items() if key != "answer"}
                    for sample in timed
                ],
            },
            indent=2,
        ),
        "utf-8",
    )
    print(f"\nwritten: {out.relative_to(ROOT)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(run(parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
