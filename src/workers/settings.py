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
    """Startup hook for the ingestion worker."""
    configure_tracing(settings, service="worker")
    configure_logging(settings)
    log.info("worker.starting", environment=settings.environment)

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
    ctx["vector_store"] = vector_store
    ctx["storage"] = storage
    ctx["settings"] = settings
    traced_embedding_service = TracedEmbeddingService(
        embedding_service, model_name=settings.embedding.model
    )
    ctx["embedding_service"] = traced_embedding_service
    ctx["ingestion_service"] = IngestionService(
        embedding_service=traced_embedding_service,
        vector_store=TracedVectorStore(vector_store),
        embedding_dimension=settings.embedding.dimensions,
        sparse_encoder=sparse_encoder,
    )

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
    """Shutdown hook for the ingestion worker."""
    log.info("worker.stopping")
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
        func(refresh_starter_questions, name="refresh_starter_questions", max_tries=1, timeout=120),
    ]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = QueueClient.get_redis_settings(settings.queue)
