# /scripts/reembed_cli.py
"""Re-enqueue ingestion for existing sources, after switching embedding model.

A new embedding (provider, model or dimensions) means a new Qdrant collection per
notebook — `VectorStore.collection_name` carries `embedding_fingerprint(...)` — so
after a switch every notebook's live collection is empty until its sources are
ingested again. This does, for many sources at once, exactly what
`POST /sources/{id}/reingest` does for one: status back to `pending`, commit, enqueue
`ingest_source`. The worker then embeds with whatever `src/.env` says *the worker*
was started with, so restart it after editing .env, before running this.

    cd src && uv run python ../scripts/reembed_cli.py --dry-run
    cd src && uv run python ../scripts/reembed_cli.py
    cd src && uv run python ../scripts/reembed_cli.py --notebook-id <uuid> --include-failed

Collections of the previous embedding are left in place on purpose: switching back
is then instant. Deleting a notebook or a source removes every embedding's copy
(`VectorStore._notebook_collections`); anything else stale can be dropped from the
Qdrant dashboard.

Each re-ingest's embedding lands in the `llm_calls` ledger as an `embed_documents`
row, written by the worker (D42), so the bill is recorded after the fact.
TODO(usage): re-embedding a large corpus on a paid provider is the single biggest
embedding bill this project can run up; an estimate *before* enqueueing — total
chunk count × tokens per chunk × price — would belong here.
"""

import argparse
import asyncio
import sys
import uuid
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from sqlalchemy import select  # noqa: E402

from config import Settings  # noqa: E402
from models.source import Source, SourceStatus  # noqa: E402
from rag.retrieval.embeddings import embedding_fingerprint  # noqa: E402
from repo.sources import SourceRepository  # noqa: E402
from services.database import Database  # noqa: E402
from services.queue import QueueClient  # noqa: E402


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--notebook-id", type=uuid.UUID, help="only this notebook")
    parser.add_argument(
        "--include-failed",
        action="store_true",
        help="also retry sources whose last ingest failed (default: processed only)",
    )
    parser.add_argument("--dry-run", action="store_true", help="list, change nothing")
    return parser.parse_args(argv)


async def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = Settings(_env_file=(SRC / ".env", SRC / ".env.local"))
    embedding = settings.embedding
    tag = embedding_fingerprint(embedding.provider, embedding.model, embedding.dimensions)
    print(
        f"embedding: {embedding.provider}/{embedding.model} ({embedding.dimensions}-d) -> "
        f"collections *__{tag}",
        file=sys.stderr,
    )

    # `pending` and `processing` are never picked: a job is already in flight for
    # them, and a second one would race its writes — the rule the reingest route's
    # 409 enforces.
    statuses = [SourceStatus.PROCESSED]
    if args.include_failed:
        statuses.append(SourceStatus.FAILED)

    query = select(Source).where(Source.status.in_(statuses)).order_by(Source.created_at)
    if args.notebook_id is not None:
        query = query.where(Source.notebook_id == args.notebook_id)

    database = Database(settings.database)
    queue = QueueClient(settings.queue)
    await database.connect()
    try:
        async with database.session() as session:
            sources = (await session.execute(query)).scalars().all()
            print(f"{len(sources)} source(s) to re-embed", file=sys.stderr)
            if args.dry_run:
                for source in sources:
                    print(f"  {source.notebook_id}  {source.id}  {source.filename}")
                return 0
            if not sources:
                return 0

            await queue.connect()
            repo = SourceRepository(session)
            for source in sources:
                # Committed one by one before its enqueue, like the route: a worker
                # must never pick up an id whose `pending` it cannot see yet.
                await repo.set_status(source, SourceStatus.PENDING, error_message=None)
                await session.commit()
                await queue.enqueue_job(func_name="ingest_source", source_id=str(source.id))
                print(f"  enqueued {source.id}  {source.filename}")
    finally:
        await queue.close()
        await database.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
