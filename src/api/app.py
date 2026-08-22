# /src/api/app.py

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from api.dependencies import managed_clients
from api.errors import register_error_handlers
from api.routes import health, me, notebooks, sources
from config import Settings, get_settings
from rag.retrieval.vector_store import VectorStore
from services.database import Database
from services.identity import build_identity_verifier
from services.queue import QueueClient
from services.storage import ObjectStorage

logger = logging.getLogger(__name__)


def _build_clients(app: FastAPI, settings: Settings) -> None:
    """Construct the clients. Nothing here talks to the network yet."""
    app.state.settings = settings
    app.state.database = Database(settings.database)
    app.state.vector_store = VectorStore(
        url=settings.qdrant.url,
        api_key=settings.qdrant.api_key,
        collection_prefix=settings.qdrant.collection_prefix,
    )
    app.state.storage = ObjectStorage(settings.storage)
    app.state.queue = QueueClient(settings.queue)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Open every client on startup, close every one on shutdown.

    A dependency that is unreachable at startup is logged and left alone rather than
    killing the boot: an API that refuses to start cannot tell anyone which
    dependency is down, and /health can. The client object still exists, and /health
    retries its connect() on each probe, so a late-arriving dependency recovers on
    its own.
    """
    _build_clients(app, app.state.settings)

    for name, client in managed_clients(app).items():
        try:
            await client.connect()
        except Exception:
            logger.warning(
                "%s unreachable at startup — booting anyway; /health will report it down",
                name,
                exc_info=True,
            )

    yield

    for name, client in managed_clients(app).items():
        try:
            await client.close()
        except Exception:
            # Shutdown is best-effort: one client failing to close must not strand
            # the ones after it in the loop.
            logger.warning("closing %s failed", name, exc_info=True)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app. `settings` is injectable so tests can point a client at a dead
    port without touching the cached global."""
    resolved = settings or get_settings()
    app = FastAPI(
        title="WorkbookLM",
        version="0.1.0",
        debug=resolved.debug,
        lifespan=lifespan,
    )
    # lifespan() runs after this returns but needs the settings then — the clients
    # themselves are built there so a second run of the same app object gets fresh ones.
    app.state.settings = resolved
    register_error_handlers(app)
    # Built here rather than in lifespan: it opens no connection and holds no
    # socket, and constructing it is where a missing Firebase project id turns into
    # a refusal to boot instead of a 401 on every request.
    app.state.identity_verifier = build_identity_verifier(resolved)
    app.include_router(health.router)
    app.include_router(me.router)
    app.include_router(notebooks.router)
    app.include_router(sources.router)
    return app
