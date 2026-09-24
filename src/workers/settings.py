# /src/workers/settings.py

import structlog
from arq import func

from common.logging import configure_logging
from common.tracing import TracedEmbeddingService, TracedVectorStore, configure_tracing
from config import Settings
from rag.ingestion.service import IngestionService
from rag.retrieval.embeddings import EmbeddingService, embedding_fingerprint
from rag.retrieval.sparse_encoder import SparseEncoder
from rag.retrieval.vector_store import VectorStore
from services.database import Database
from services.llm.factory import build_chat_model
from services.queue import QueueClient
from services.storage import ObjectStorage
from workers.ingestion_worker import ingest_source
from workers.suggestion_worker import refresh_starter_questions

settings = Settings()

log = structlog.get_logger(__name__)

async def startup(ctx):
    """Startup hook for the ingestion worker.
    This function is called when the worker starts up. It initializes the necessary
    components and adds them to the context.
    """
    # First thing the process does: arq logs its own startup through stdlib logging,
    # and this is what routes those lines into the same format as the job lines.
    # Tracing first, for the reason `api/app.py` gives — the log chain is built from
    # whether a tracer provider exists. The worker shares the API's Phoenix project
    # (`workbooklm.service` tells them apart): an answer and the ingest behind the
    # chunks it cited are read together.
    configure_tracing(settings, service="worker")
    configure_logging(settings)
    log.info("worker.starting", environment=settings.environment)

    # Initialize the database session, vector store, and storage
    database = Database(settings.database)
    vector_store = VectorStore(
        url=settings.qdrant.url,
        api_key=settings.qdrant.api_key,
        collection_prefix=settings.qdrant.collection_prefix,
        embedding_tag=embedding_fingerprint(
            settings.embedding.provider, settings.embedding.model, settings.embedding.dimensions
        ),
    )
    storage = ObjectStorage(settings.storage)
    # Loose constructor parameters, not a Settings object: `rag/` never imports
    # `config` (constraint 2), so this mapping is the worker's job — and it is the
    # one `scripts/ingest_cli.py` and `eval/` copy to prove they run the same engine.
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
        if settings.sparse_embedding.enabled
        else None
    )

    await database.connect()
    await vector_store.connect()
    await storage.connect()
    ctx["database"] = database
    # The wrappers, not `.client`: the job calls `storage.download()` and
    # `vector_store.ensure_collection()`, which are methods of these classes and not
    # of the boto3/qdrant clients they hold. Handing over the raw client also loses
    # the one thing shutdown needs — the lifecycle these own.
    ctx["vector_store"] = vector_store
    ctx["storage"] = storage
    ctx["settings"] = settings
    # Built once per worker process rather than per job: constructing the embedder
    # resolves a provider and opens an HTTP client, and doing that thousands of times
    # is pure overhead for an object that holds no per-job state.
    # The wrappers put the embedding batch and the upsert inside `ingest.source` as
    # spans of their own, so a slow ingest says which half was slow.
    traced_embedding_service = TracedEmbeddingService(
        embedding_service, model_name=settings.embedding.model
    )
    # Also on the context by itself: each job wraps it in a `MeteredEmbeddingService`
    # carrying that job's usage sink and hands the wrapper to `ingest()`.
    ctx["embedding_service"] = traced_embedding_service
    ctx["ingestion_service"] = IngestionService(
        embedding_service=traced_embedding_service,
        vector_store=TracedVectorStore(vector_store),
        embedding_dimension=settings.embedding.dimensions,
        sparse_encoder=sparse_encoder,
    )

    # The one chat-model call the worker makes: a notebook's starter questions. A
    # model that cannot be built costs those chips, never ingestion — the same
    # principle as the API's placeholder engine.
    try:
        ctx["chat_model"] = build_chat_model(settings)
    except Exception:
        ctx["chat_model"] = None
        log.warning(
            "worker.chat_model_unavailable",
            provider=settings.llm.provider,
            detail="starter questions will not be generated",
            exc_info=True,
        )

    log.info("worker.started")

async def shutdown(ctx):
    """Shutdown hook for the ingestion worker.
    This function is called when the worker is shutting down. It cleans up the
    components initialized during startup.
    """
    log.info("worker.stopping")
    # Clean up the database session, vector store, and storage
    if 'database' in ctx:
        await ctx['database'].close()
    if 'vector_store' in ctx:
        await ctx['vector_store'].close()
    if 'storage' in ctx:
        await ctx['storage'].close()
    log.info("worker.stopped")

class WorkerSettings:
    """Settings for the ingestion worker."""

    functions = [
        func(
            ingest_source,
            name="ingest_source",
            max_tries=settings.queue.max_tries,
            timeout=settings.queue.job_timeout_seconds
        ),
        # One try: the job is idempotent and best effort, and the next read of a
        # stale notebook enqueues it again (services/suggestions.py).
        func(refresh_starter_questions, name="refresh_starter_questions", max_tries=1, timeout=120),
    ]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = QueueClient.get_redis_settings(settings.queue)
