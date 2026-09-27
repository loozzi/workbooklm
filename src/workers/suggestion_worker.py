# /src/workers/suggestion_worker.py

import time
import uuid

import structlog

from common.tracing import operation_span
from config import Settings
from models.notebook import Notebook
from rag.generation.suggester import LLMQuestionSuggester
from repo.llm_calls import LlmCallRepository
from services.llm.client import LLMClient
from services.llm.usage import ListUsageSink
from services.suggestions import processed_source_ids, starter_fingerprint

log = structlog.get_logger(__name__)


async def refresh_starter_questions(ctx, notebook_id: str) -> None:
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(job_id=ctx.get("job_id"), notebook_id=notebook_id)
    started = time.perf_counter()

    database = ctx.get("database")
    vector_store = ctx.get("vector_store")
    settings: Settings | None = ctx.get("settings")
    chat_model = ctx.get("chat_model")
    if database is None or vector_store is None or settings is None:
        log.error("starters.context_incomplete")
        return
    if chat_model is None or settings.suggestions.starter_count == 0:
        log.info("starters.skipped", reason="no chat model" if chat_model is None else "off")
        return

    notebook_uuid = uuid.UUID(notebook_id)
    async with operation_span(
        "suggest.starters", **{"workbooklm.notebook_id": notebook_id}
    ), database.session() as session:
        notebook = await session.get(Notebook, notebook_uuid)
        if notebook is None:
            log.info("starters.notebook_missing")
            return
        source_ids = await processed_source_ids(session, notebook_uuid)
        fingerprint = starter_fingerprint(source_ids)
        if notebook.starter_fingerprint == fingerprint:
            log.info("starters.up_to_date")
            return
        owner_id = notebook.user_id

        questions: list[str] = []
        usage = ListUsageSink()
        if source_ids:
            chunks = await vector_store.sample_chunks(
                notebook_uuid,
                source_ids[: settings.suggestions.starter_max_sources],
                per_source=settings.suggestions.starter_chunks_per_source,
            )
            llm = LLMClient(
                model=chat_model,
                provider=settings.llm.provider,
                model_name=settings.llm.model,
                sink=usage,
                notebook_id=notebook_uuid,
            )
            questions = await LLMQuestionSuggester(llm).astarters(
                [chunk.text for chunk in chunks], count=settings.suggestions.starter_count
            )
            await _record_usage(database, usage, owner_id)
            if not questions:
                log.warning("starters.empty", sampled_chunks=len(chunks))
                return

        notebook.starter_questions = questions
        notebook.starter_fingerprint = fingerprint
        await session.commit()
        log.info(
            "starters.refreshed",
            count=len(questions),
            sources=len(source_ids),
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
        )


async def _record_usage(database, usage: ListUsageSink, owner_id: uuid.UUID | None) -> None:
    """The starter call on the owner's bill, like an ingest's embeddings. Never raises."""
    if not usage.records:
        return
    try:
        async with database.session() as session:
            await LlmCallRepository(session).add_many(usage.records, user_id=owner_id)
            await session.commit()
    except Exception as exc:  # noqa: BLE001 - a lost ledger batch must not fail the job
        log.warning("llm_calls.write_failed", error_type=type(exc).__name__)
