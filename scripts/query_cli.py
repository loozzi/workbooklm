# /scripts/query_cli.py
"""Run one retrieval against a notebook's collection and print the ranked chunks.

The counterpart to `ingest_cli.py`: that one fills a collection, this one reads it
back. No FastAPI, no Postgres, no queue — it builds `RetrievalPipeline` from the same
loose constructor parameters `workers/settings.py` maps, which is the whole point of
the dependency rule. If this script needs something the worker does not, the `rag/`
boundary has leaked.

`--mode` is the flag that matters. Retrieval has two legs, and the only way to know
which one is carrying a query is to run them apart:

    cd src && uv run python ../scripts/query_cli.py "cache invalidation" --mode sparse
    cd src && uv run python ../scripts/query_cli.py "cache invalidation" --mode dense
    cd src && uv run python ../scripts/query_cli.py "cache invalidation" --mode hybrid

Sparse-only spends no embedding call at all, so it answers in milliseconds and repeats
identically — the cheapest way to sanity-check a collection before trusting any number
out of `eval/`.
"""

import argparse
import asyncio
import re
import sys
import uuid
from pathlib import Path

# `rag` and `config` live under src/, which is not on the path when this file is run
# from the repo root. Inserting it here rather than requiring a particular CWD keeps
# the script runnable from anywhere; `_env_file` below does the same for settings.
SRC = Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from config import Settings  # noqa: E402
from rag.retrieval.embeddings import EmbeddingService, embedding_fingerprint  # noqa: E402
from rag.retrieval.pipeline import RetrievalPipeline  # noqa: E402
from rag.retrieval.sparse_encoder import SparseEncoder  # noqa: E402
from rag.retrieval.vector_store import VectorStore  # noqa: E402
from rag.schemas import RetrievalConfig, RetrievalResult  # noqa: E402

# A fixed default so re-running without --notebook-id always lands in the same demo
# collection. `ingest_cli.py` uses the same constant, which is what makes "ingest then
# query" work with no flags on either side.
DEMO_NOTEBOOK_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")

PREVIEW_CHARS = 240
WHITESPACE = re.compile(r"\s+")


def build_config(mode: str, top_k: int) -> RetrievalConfig:
    """Map a mode name onto the config the pipeline actually runs.

    `fusion_strategy="none"` is not optional for the single-leg modes —
    `RetrievalConfig` refuses `rrf` with one leg enabled, because RRF over a single
    ranked list only rescales it and would produce a quietly meaningless result.
    """
    dense = mode in ("dense", "hybrid")
    sparse = mode in ("sparse", "hybrid")
    return RetrievalConfig(
        # No rewriting: no rewriter is implemented yet, and a query the user did not
        # type is the wrong thing to be debugging a collection with anyway.
        rewrite_strategy="none",
        dense_enabled=dense,
        sparse_enabled=sparse,
        fusion_strategy="rrf" if (dense and sparse) else "none",
        rerank_strategy="none",
        dense_top_k=top_k,
        sparse_top_k=top_k,
        final_top_k=top_k,
    )


def preview(text: str) -> str:
    """One line of chunk text. Newlines collapsed so a table does not eat the screen."""
    flat = WHITESPACE.sub(" ", text).strip()
    return flat if len(flat) <= PREVIEW_CHARS else flat[:PREVIEW_CHARS] + "…"


def render(result: RetrievalResult, collection: str) -> None:
    print(f"\ncollection : {collection}")
    print(f"query      : {result.original_query!r}")
    scope = "all sources" if result.source_ids is None else ", ".join(
        str(source_id)[:8] for source_id in result.source_ids
    )
    print(f"scope      : {scope}")
    print(
        f"timings    : search {result.timings.search_ms:.0f} ms"
        f"  |  rerank {result.timings.rerank_ms:.0f} ms"
        f"  |  total {result.timings.total_ms:.0f} ms"
    )
    # candidates is measured before the final cut, so a gap means final_top_k dropped
    # chunks that were retrieved — the number to look at before blaming retrieval.
    print(f"candidates : {result.candidate_count} retrieved, {len(result.chunks)} returned\n")

    if not result.chunks:
        print("  (nothing matched)")
        print(
            "\n  If this is --mode sparse, the likely cause is points stored without a\n"
            "  sparse vector: ingested before WORKBOOKLM_SPARSE_EMBEDDING__ENABLED was\n"
            "  on. Sparse search skips them silently. Re-ingest to fill the slot.\n"
            "\n  In any mode: points ingested before notebook_id was stamped on the\n"
            "  payload never match the notebook filter every search carries. Re-ingest.\n"
        )
        return

    for rank, scored in enumerate(result.chunks, start=1):
        chunk = scored.chunk
        # source_id + chunk_index, not point_id: they are what identifies the chunk in
        # the eval dataset and in a Qdrant dashboard filter.
        where = f"{chunk.source_type} {str(chunk.source_id)[:8]}#{chunk.chunk_index}"
        if chunk.page_number is not None:
            where += f" p.{chunk.page_number}"
        if chunk.section_path:
            where += f" [{' > '.join(chunk.section_path)}]"
        print(f"  {rank:>2}. {scored.score:>8.4f}  {scored.source:<6}  {where}")
        print(f"      {preview(chunk.text)}\n")


async def run(args: argparse.Namespace) -> int:
    # Explicit env files rather than the CWD-relative default in `SettingsConfigDict`,
    # so the script reads src/.env whether it is launched from src/ or the repo root.
    settings = Settings(_env_file=(SRC / ".env", SRC / ".env.local"))

    needs_sparse = args.mode in ("sparse", "hybrid")
    if needs_sparse and not settings.sparse_embedding.enabled:
        # A warning, not an error: the setting governs *ingest*, and querying a
        # collection filled while it was on is perfectly valid. Silence here is what
        # would turn an empty result into a mystery.
        print(
            "warning: WORKBOOKLM_SPARSE_EMBEDDING__ENABLED is false, so anything\n"
            "         ingested with this config has no sparse vector to match.",
            file=sys.stderr,
        )

    # The same mapping `workers/settings.py` performs, copied rather than re-derived:
    # that is what makes "the CLI runs the engine the worker runs" true.
    embedding_service = EmbeddingService(
        provider=settings.embedding.provider,
        model=settings.embedding.model,
        base_url=settings.embedding.base_url,
        api_key=settings.embedding.api_key,
        account_id=settings.embedding.account_id,
        dimensions=settings.embedding.dimensions,
    )
    sparse_encoder = (
        SparseEncoder(
            model=settings.sparse_embedding.model,
            language=settings.sparse_embedding.language,
            disable_stemmer=settings.sparse_embedding.disable_stemmer,
            cache_dir=settings.sparse_embedding.cache_dir,
        )
        if needs_sparse
        else None
    )

    async with VectorStore(
        url=settings.qdrant.url,
        api_key=settings.qdrant.api_key,
        collection_prefix=settings.qdrant.collection_prefix,
        embedding_tag=embedding_fingerprint(
            settings.embedding.provider, settings.embedding.model, settings.embedding.dimensions
        ),
    ) as vector_store:
        collection = vector_store.collection_name(args.notebook_id)
        if not await vector_store.client.collection_exists(collection):
            print(
                f"collection {collection!r} does not exist — ingest something into "
                f"notebook {args.notebook_id} first.",
                file=sys.stderr,
            )
            return 1

        pipeline = RetrievalPipeline(
            embedding_service=embedding_service,
            vector_store=vector_store,
            embedding_dimension=settings.embedding.dimensions,
            sparse_encoder=sparse_encoder,
        )
        result = await pipeline.aretrieve(
            notebook_id=args.notebook_id,
            query=args.query,
            config=build_config(args.mode, args.top_k),
            source_ids=args.source_ids,
        )

    render(result, collection)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Query a notebook's Qdrant collection through RetrievalPipeline.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("query", help="the question to search with")
    parser.add_argument(
        "--notebook-id",
        type=uuid.UUID,
        default=DEMO_NOTEBOOK_ID,
        help="which notebook's collection to search",
    )
    parser.add_argument(
        "--mode",
        choices=("sparse", "dense", "hybrid"),
        default="hybrid",
        help="which retrieval leg(s) to run; sparse makes no embedding call",
    )
    parser.add_argument("--top-k", type=int, default=10, help="how many chunks to return")
    parser.add_argument(
        "--source-id",
        dest="source_ids",
        type=uuid.UUID,
        action="append",
        help="restrict the search to this source (repeatable); unset searches every source",
    )

    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
