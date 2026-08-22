# /src/workers/settings.py

import structlog
from arq import func

from common.logging import configure_logging
from config import Settings
from rag.retrieval.vector_store import VectorStore
from services.database import Database
from services.queue import QueueClient
from services.storage import ObjectStorage
from workers.ingestion_worker import ingest_source

settings = Settings()

log = structlog.get_logger(__name__)

async def startup(ctx):
    """Startup hook for the ingestion worker.
    This function is called when the worker starts up. It initializes the necessary
    components and adds them to the context.
    """
    # First thing the process does: arq logs its own startup through stdlib logging,
    # and this is what routes those lines into the same format as the job lines.
    configure_logging(settings)
    log.info("worker.starting", environment=settings.environment)

    # Initialize the database session, vector store, and storage
    database = Database(settings.database)
    vector_store = VectorStore(
        url=settings.qdrant.url,
        api_key=settings.qdrant.api_key,
        collection_prefix=settings.qdrant.collection_prefix,
    )
    storage = ObjectStorage(settings.storage)

    await database.connect()
    await vector_store.connect()
    await storage.connect()
    ctx["database"] = database
    ctx["vector_store"] = vector_store.client
    ctx["storage"] = storage.client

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
    ]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = QueueClient.get_redis_settings(settings.queue)
