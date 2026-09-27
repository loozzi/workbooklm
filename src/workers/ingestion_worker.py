# /src/workers/ingestion_worker.py

import asyncio
import tempfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import structlog
from arq import Retry
from openinference.semconv.trace import SpanAttributes

from common.tracing import current_span, operation_span
from config import Settings
from models.ingestion_job import IngestionJob, IngestionJobStatus
from models.notebook import Notebook
from models.source import Source, SourceStatus, SourceType
from rag.ingestion.loaders.web_loader import WebLoader
from rag.schemas import (
    ChunkConfig,
    ChunkerError,
    LoaderError,
    SourceMetadata,
    WebFetchConfig,
    WebLoaderMethod,
)
from repo.ingestion_job import IngestionJobRepository
from repo.llm_calls import LlmCallRepository
from repo.sources import SourceRepository
from services.llm.embeddings import MeteredEmbeddingService
from services.llm.schemas import LLMUsage
from services.llm.usage import ListUsageSink
from services.storage import ObjectStorage
from services.suggestions import (
    processed_source_ids,
    request_starter_refresh,
    starter_fingerprint,
)

log = structlog.get_logger(__name__)

_DEADLINE_MARGIN_SECONDS = 15


async def ingest_source(ctx, source_id: str) -> None:
    """Take one source from `pending` to `processed`, or to a readable failure."""
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(
        job_id=ctx.get("job_id"),
        job_try=ctx.get("job_try", 1),
        source_id=source_id,
    )
    started = time.perf_counter()

    database = ctx.get("database")
    storage = ctx.get("storage")
    ingestion_service = ctx.get("ingestion_service")
    embedding_service = ctx.get("embedding_service")
    settings: Settings | None = ctx.get("settings")

    if any(
        component is None
        for component in [database, storage, ingestion_service, embedding_service, settings]
    ):
        log.error("ingest.context_incomplete")
        raise ValueError("One or more required components are not available in the context.")
    async with operation_span(
        "ingest.source",
        **{"workbooklm.source_id": source_id, "workbooklm.job_try": str(ctx.get("job_try", 1))},
    ), database.session() as db_session:
        source_repo = SourceRepository(db_session)
        ingestion_job_repo = IngestionJobRepository(db_session)
        source = await source_repo.get_source_by_id(uuid.UUID(source_id))

        if not source:
            log.warning("ingest.source_missing")
            return

        structlog.contextvars.bind_contextvars(notebook_id=str(source.notebook_id))
        log.info("ingest.started", source_type=source.source_type.value)
        root_span = current_span()
        root_span.set(
            **{
                SpanAttributes.INPUT_VALUE: source.filename,
                "workbooklm.notebook_id": str(source.notebook_id),
            }
        )

        job_try = ctx.get("job_try", 1)
        ingestion_job = await ingestion_job_repo.create(
            IngestionJob(
                source_id=source.id,
                status=IngestionJobStatus.RUNNING,
                retry_count=job_try,
                max_retries=settings.queue.max_tries,
                started_at=datetime.now(UTC),
            )
        )
        await source_repo.set_status(source, status=SourceStatus.PROCESSING)
        await db_session.commit()

        notebook = await db_session.get(Notebook, source.notebook_id)
        owner_id = notebook.user_id if notebook is not None else None
        usage = ListUsageSink()
        metered_embedder = MeteredEmbeddingService(
            embedding_service,
            operation="embed_documents",
            provider=settings.embedding.provider,
            model_name=settings.embedding.model,
            sink=usage,
            notebook_id=source.notebook_id,
        )

        deadline = _deadline_seconds(settings)
        try:
            with tempfile.TemporaryDirectory(prefix="workbooklm-ingest-") as tmpdir:
                budget = asyncio.timeout(deadline)
                try:
                    async with budget:
                        file_path, metadata = await _materialize(
                            source,
                            directory=Path(tmpdir),
                            storage=storage,
                            source_repo=source_repo,
                            settings=settings,
                        )
                        await db_session.commit()

                        chunks = await ingestion_service.ingest(
                            file_path,
                            metadata,
                            _chunk_config(settings),
                            notebook_id=source.notebook_id,
                            embedding_service=metered_embedder,
                        )
                except TimeoutError as e:
                    if not budget.expired():
                        raise
                    raise TimeoutError(
                        f"Ingestion did not finish within {deadline:.0f}s "
                        "(queue.job_timeout_seconds)."
                    ) from e

            await source_repo.record_chunks(source, chunk_count=len(chunks))
            await source_repo.set_status(source, status=SourceStatus.PROCESSED)
            await ingestion_job_repo.finish(ingestion_job, status=IngestionJobStatus.COMPLETED)
            await db_session.commit()
            root_span.set(**{SpanAttributes.OUTPUT_VALUE: f"{len(chunks)} chunks"})
            log.info(
                "ingest.completed",
                chunk_count=len(chunks),
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
            await _request_starters(ctx, db_session, source.notebook_id, settings)
        except (LoaderError, ChunkerError) as e:
            log.error("ingest.failed", exc_info=True)
            await db_session.rollback()
            await source_repo.set_status(source, status=SourceStatus.FAILED, error_message=str(e))
            await ingestion_job_repo.finish(
                ingestion_job,
                status=IngestionJobStatus.DEAD,
                error_message=str(e),
                error_type=type(e).__name__,
            )
            await db_session.commit()

        except Exception as e:
            max_tries = settings.queue.max_tries
            await db_session.rollback()
            if job_try >= max_tries:
                await source_repo.set_status(
                    source, status=SourceStatus.FAILED, error_message=str(e)
                )
                await ingestion_job_repo.finish(
                    ingestion_job,
                    status=IngestionJobStatus.DEAD,
                    error_message=str(e),
                    error_type=type(e).__name__,
                )
                await db_session.commit()
                log.error(
                    "ingest.failed",
                    max_tries=max_tries,
                    duration_ms=round((time.perf_counter() - started) * 1000, 2),
                    exc_info=True,
                )
                raise e
            await ingestion_job_repo.finish(
                ingestion_job,
                status=IngestionJobStatus.FAILED,
                error_message=str(e),
                error_type=type(e).__name__,
            )
            await db_session.commit()
            log.warning(
                "ingest.retry_scheduled",
                max_tries=max_tries,
                defer_seconds=settings.queue.retry_delay_seconds * job_try,
                exc_info=True,
            )
            raise Retry(defer=settings.queue.retry_delay_seconds * job_try) from e
        finally:
            await _record_usage(
                database, usage.records, job_id=ingestion_job.id, user_id=owner_id
            )


async def _materialize(
    source: Source,
    *,
    directory: Path,
    storage: ObjectStorage,
    source_repo: SourceRepository,
    settings: Settings,
) -> tuple[Path, SourceMetadata]:
    """Put the source's bytes on local disk and describe them to the loader."""
    match source.source_type:
        case SourceType.PDF | SourceType.TEXT:
            file_path = directory / (Path(source.filename).name or "source")
            await storage.download(source.storage_key, file_path)
            return file_path, SourceMetadata(
                source_id=source.id,
                source_type=source.source_type.value,
                filename=source.filename,
            )

        case SourceType.WEB:
            url = source.filename
            fetch_config = _fetch_config(settings)
            page = await WebLoader(fetch_config).fetch(url)
            title = await asyncio.to_thread(WebLoader.title_of, page)

            storage_key = ObjectStorage.key_for(
                source.notebook_id, source.id, f"source{page.suffix}"
            )
            await storage.put(storage_key, page.content, content_type=page.content_type)
            await source_repo.record_archive(
                source,
                storage_key=storage_key,
                file_size_bytes=len(page.content),
                metadata={
                    "fetch_method": page.method.value,
                    "final_url": page.url,
                    "content_type": page.content_type,
                    "fetched_at": datetime.now(UTC).isoformat(),
                    "title": title,
                },
            )

            file_path = directory / f"source{page.suffix}"
            file_path.write_bytes(page.content)
            return file_path, SourceMetadata(
                source_id=source.id,
                source_type=source.source_type.value,
                filename=url,
                url=page.url,
            )

        case unsupported:
            raise ValueError(f"Unsupported source type: {unsupported}")


async def _request_starters(ctx, db_session, notebook_id: uuid.UUID, settings: Settings) -> None:
    """Ask for the notebook's starter questions to be regenerated."""
    redis = ctx.get("redis")
    if redis is None or settings.suggestions.starter_count == 0:
        return
    try:
        fingerprint = starter_fingerprint(await processed_source_ids(db_session, notebook_id))
    except Exception as exc:  # noqa: BLE001 - see above
        log.warning("starters.fingerprint_failed", error_type=type(exc).__name__)
        return
    await request_starter_refresh(
        redis.enqueue_job,
        notebook_id,
        fingerprint,
        defer_seconds=settings.suggestions.starter_debounce_seconds,
    )


async def _record_usage(
    database,
    records: list[LLMUsage],
    *,
    job_id: uuid.UUID,
    user_id: uuid.UUID | None,
) -> None:
    """Batch-insert one attempt's usage into `llm_calls`."""
    if not records:
        return
    try:
        async with database.session() as session:
            await LlmCallRepository(session).add_many(records, user_id=user_id, job_id=job_id)
            await session.commit()
    except Exception as exc:  # noqa: BLE001 - a lost ledger batch must not fail the job
        log.warning(
            "llm_calls.write_failed", error_type=type(exc).__name__, calls=len(records)
        )


def _deadline_seconds(settings: Settings) -> float:
    """The job's own budget: a little under arq's `timeout`, so this one fires first."""
    timeout = settings.queue.job_timeout_seconds
    return timeout - min(_DEADLINE_MARGIN_SECONDS, timeout * 0.1)


def _chunk_config(settings: Settings) -> ChunkConfig:
    """`IngestionSettings` → the engine's own config object."""
    return ChunkConfig(
        chunk_size=settings.ingestion.chunk_size,
        chunk_overlap=settings.ingestion.chunk_overlap,
        min_chunk_size=settings.ingestion.min_chunk_size,
        tokenizer=settings.ingestion.tokenizer,
    )


def _fetch_config(settings: Settings) -> WebFetchConfig:
    """`IngestionSettings` → `WebFetchConfig`, for the same reason as `_chunk_config`."""
    return WebFetchConfig(
        method=WebLoaderMethod(settings.ingestion.fetch_method),
        timeout_seconds=settings.ingestion.fetch_timeout_seconds,
        max_size_mb=settings.ingestion.max_fetch_size_mb,
        max_redirects=settings.ingestion.max_fetch_redirects,
        jina_api_key=settings.ingestion.jina_api_key,
    )
