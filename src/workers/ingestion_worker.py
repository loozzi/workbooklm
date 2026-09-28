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
from repo.sources import SourceRepository
from services.answer_timings import elapsed_ms
from services.ledger import record_usage
from services.llm.embeddings import MeteredEmbeddingService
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
    job_try = ctx.get("job_try", 1)
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(
        job_id=ctx.get("job_id"), job_try=job_try, source_id=source_id
    )
    started = time.perf_counter()
    settings: Settings = ctx["settings"]
    database = ctx["database"]

    async with operation_span(
        "ingest.source",
        **{"workbooklm.source_id": source_id, "workbooklm.job_try": str(job_try)},
    ), database.session() as db_session:
        sources = SourceRepository(db_session)
        jobs = IngestionJobRepository(db_session)
        source = await sources.get_source_by_id(uuid.UUID(source_id))
        if not source:
            log.warning("ingest.source_missing")
            return

        structlog.contextvars.bind_contextvars(notebook_id=str(source.notebook_id))
        log.info("ingest.started", source_type=source.source_type.value)
        span = current_span()
        span.set(
            **{
                SpanAttributes.INPUT_VALUE: source.filename,
                "workbooklm.notebook_id": str(source.notebook_id),
            }
        )
        job = await jobs.create(
            IngestionJob(
                source_id=source.id,
                status=IngestionJobStatus.RUNNING,
                retry_count=job_try,
                max_retries=settings.queue.max_tries,
                started_at=datetime.now(UTC),
            )
        )
        await sources.set_status(source, status=SourceStatus.PROCESSING)
        await db_session.commit()
        notebook = await db_session.get(Notebook, source.notebook_id)
        owner_id = notebook.user_id if notebook is not None else None
        usage = ListUsageSink()

        async def fail(error: Exception, *, dead: bool) -> None:
            await db_session.rollback()
            if dead:
                await sources.set_status(
                    source, status=SourceStatus.FAILED, error_message=str(error)
                )
            await jobs.finish(
                job,
                status=IngestionJobStatus.DEAD if dead else IngestionJobStatus.FAILED,
                error_message=str(error),
                error_type=type(error).__name__,
            )
            await db_session.commit()

        try:
            chunk_count = await _ingest(ctx, source, sources, db_session, usage)
            await sources.record_chunks(source, chunk_count=chunk_count)
            await sources.set_status(source, status=SourceStatus.PROCESSED)
            await jobs.finish(job, status=IngestionJobStatus.COMPLETED)
            await db_session.commit()
            span.set(**{SpanAttributes.OUTPUT_VALUE: f"{chunk_count} chunks"})
            log.info("ingest.completed", chunk_count=chunk_count, duration_ms=_ms(started))
            await _request_starters(ctx, db_session, source.notebook_id, settings)
        except (LoaderError, ChunkerError) as e:
            log.error("ingest.failed", exc_info=True)
            await fail(e, dead=True)
        except Exception as e:
            max_tries = settings.queue.max_tries
            if job_try >= max_tries:
                await fail(e, dead=True)
                log.error(
                    "ingest.failed", max_tries=max_tries, duration_ms=_ms(started), exc_info=True
                )
                raise
            await fail(e, dead=False)
            defer = settings.queue.retry_delay_seconds * job_try
            log.warning(
                "ingest.retry_scheduled", max_tries=max_tries, defer_seconds=defer, exc_info=True
            )
            raise Retry(defer=defer) from e
        finally:
            await record_usage(database.session, usage.records, job_id=job.id, user_id=owner_id)


async def _ingest(
    ctx, source: Source, sources: SourceRepository, db_session, usage: ListUsageSink
) -> int:
    """Fetch or download the source and index it, within the job's deadline; the chunk count."""
    settings: Settings = ctx["settings"]
    embedder = MeteredEmbeddingService(
        ctx["embedding_service"],
        operation="embed_documents",
        provider=settings.embedding.provider,
        model_name=settings.embedding.model,
        sink=usage,
        notebook_id=source.notebook_id,
    )
    deadline = _deadline_seconds(settings)
    with tempfile.TemporaryDirectory(prefix="workbooklm-ingest-") as tmpdir:
        try:
            async with asyncio.timeout(deadline) as budget:
                file_path, metadata = await _materialize(
                    source,
                    directory=Path(tmpdir),
                    storage=ctx["storage"],
                    source_repo=sources,
                    settings=settings,
                )
                await db_session.commit()
                chunks = await ctx["ingestion_service"].ingest(
                    file_path,
                    metadata,
                    _chunk_config(settings),
                    notebook_id=source.notebook_id,
                    embedding_service=embedder,
                )
        except TimeoutError as e:
            if not budget.expired():
                raise
            raise TimeoutError(
                f"Ingestion did not finish within {deadline:.0f}s (queue.job_timeout_seconds)."
            ) from e
    return len(chunks)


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


def _deadline_seconds(settings: Settings) -> float:
    """The job's own budget: a little under arq's `timeout`, so this one fires first."""
    timeout = settings.queue.job_timeout_seconds
    return timeout - min(_DEADLINE_MARGIN_SECONDS, timeout * 0.1)


def _chunk_config(settings: Settings) -> ChunkConfig:
    """`IngestionSettings` → the engine's own config object, field for field."""
    return ChunkConfig(**settings.ingestion.model_dump(include=set(ChunkConfig.model_fields)))


def _ms(started: float) -> float:
    return round(elapsed_ms(started), 2)


def _fetch_config(settings: Settings) -> WebFetchConfig:
    """`IngestionSettings` → `WebFetchConfig`, for the same reason as `_chunk_config`."""
    return WebFetchConfig(
        method=WebLoaderMethod(settings.ingestion.fetch_method),
        timeout_seconds=settings.ingestion.fetch_timeout_seconds,
        max_size_mb=settings.ingestion.max_fetch_size_mb,
        max_redirects=settings.ingestion.max_fetch_redirects,
        jina_api_key=settings.ingestion.jina_api_key,
    )
