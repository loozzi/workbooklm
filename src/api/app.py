# /src/api/app.py

import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api.dependencies import managed_clients
from api.errors import register_error_handlers
from api.routes import admin, chat, chunks, health, me, notebooks, sources, usage
from common.logging import configure_logging
from common.tracing import TracedEmbeddingService, TracedVectorStore, configure_tracing
from config import Settings, get_settings
from rag.retrieval.embeddings import EmbeddingService, embedding_fingerprint
from rag.retrieval.sparse_encoder import SparseEncoder
from rag.retrieval.vector_store import VectorStore
from services.chat_answers import AnswerEngineProtocol, PlaceholderAnswerEngine
from services.chat_runner import ChatRunner
from services.chat_stream import ChatStream
from services.database import Database
from services.identity import build_identity_verifier
from services.llm.factory import build_chat_model
from services.queue import QueueClient
from services.rag_answers import RagAnswerEngine
from services.storage import ObjectStorage

log = structlog.get_logger(__name__)


def _build_clients(app: FastAPI, settings: Settings) -> None:
    """Construct the clients. Nothing here talks to the network yet."""
    app.state.settings = settings
    app.state.database = Database(settings.database)
    app.state.vector_store = VectorStore(
        url=settings.qdrant.url,
        api_key=settings.qdrant.api_key,
        collection_prefix=settings.qdrant.collection_prefix,
        embedding_tag=embedding_fingerprint(
            settings.embedding.provider, settings.embedding.model, settings.embedding.dimensions
        ),
    )
    app.state.storage = ObjectStorage(settings.storage)
    app.state.queue = QueueClient(settings.queue)
    app.state.chat_stream = ChatStream(
        settings.queue.dsn, ttl_seconds=settings.chat.thread_ttl_seconds
    )
    app.state.chat_session_factory = app.state.database.session
    app.state.chat_runner = ChatRunner(app.state.chat_stream)
    app.state.answer_engine = _build_answer_engine(settings, app.state.vector_store)
    app.state.session_titler = app.state.answer_engine
    app.state.question_suggester = (
        app.state.answer_engine
        if hasattr(app.state.answer_engine, "suggest_followups")
        and settings.suggestions.followup_count > 0
        else None
    )


def _build_answer_engine(
    settings: Settings, vector_store: VectorStore
) -> AnswerEngineProtocol:
    """The real engine, or the placeholder when a model cannot be built at all."""
    try:
        chat_model = build_chat_model(settings)
    except Exception:
        log.warning(
            "chat.model_unavailable",
            provider=settings.llm.provider,
            model=settings.llm.model,
            detail="falling back to the placeholder answer engine; chat will echo",
            exc_info=True,
        )
        return PlaceholderAnswerEngine()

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
    return RagAnswerEngine(
        settings=settings,
        chat_model=chat_model,
        embedding_service=TracedEmbeddingService(
            embedding_service, model_name=settings.embedding.model
        ),
        vector_store=TracedVectorStore(vector_store),
        verification_embedding_service=TracedEmbeddingService(
            embedding_service, model_name=settings.embedding.model, span_name="verify.embed"
        ),
        sparse_encoder=sparse_encoder,
    )


class RequestContextMiddleware:
    """Scope a request_id to each request, and log the one line that closes it."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = Headers(scope=scope).get("x-request-id") or uuid.uuid4().hex
        started = time.perf_counter()
        status_code = 500

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                message.setdefault("headers", [])
                message["headers"].append((b"x-request-id", request_id.encode()))
            await send(message)

        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            request_id=request_id,
            method=scope["method"],
            path=scope["path"],
        )
        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            log.exception("http.request_failed", duration_ms=_elapsed_ms(started))
            raise
        else:
            log.info("http.request", status_code=status_code, duration_ms=_elapsed_ms(started))
        finally:
            structlog.contextvars.clear_contextvars()


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 2)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Open every client on startup, close every one on shutdown."""
    _build_clients(app, app.state.settings)

    settings: Settings = app.state.settings
    log.info(
        "api.starting",
        environment=settings.environment,
        auth_enabled=settings.auth.enabled,
        auth_provider=settings.auth.provider,
    )

    for name, client in managed_clients(app).items():
        try:
            await client.connect()
        except Exception:
            log.warning(
                "client.unreachable_at_startup",
                client=name,
                detail="booting anyway; /health will report it down",
                exc_info=True,
            )

    log.info("api.started")

    yield

    log.info("api.stopping")

    await app.state.chat_runner.drain(timeout=settings.chat.shutdown_grace_seconds)

    for name, client in managed_clients(app).items():
        try:
            await client.close()
        except Exception:
            log.warning("client.close_failed", client=name, exc_info=True)

    log.info("api.stopped")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app."""
    resolved = settings or get_settings()
    configure_tracing(resolved, service="api")
    configure_logging(resolved)
    app = FastAPI(
        title="WorkbookLM",
        version="0.1.0",
        debug=resolved.debug,
        lifespan=lifespan,
    )
    app.state.settings = resolved
    app.add_middleware(RequestContextMiddleware)
    register_error_handlers(app)
    app.state.identity_verifier = build_identity_verifier(resolved)
    app.include_router(admin.router)
    app.include_router(chat.router)
    app.include_router(chunks.router)
    app.include_router(health.router)
    app.include_router(me.router)
    app.include_router(notebooks.router)
    app.include_router(sources.router)
    app.include_router(usage.router)
    return app
