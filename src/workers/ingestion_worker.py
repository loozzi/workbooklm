# /src/workers/ingestion_worker.py

import time
import uuid

import structlog
from arq import Retry

from config import get_settings
from models.source import SourceStatus, SourceType
from repo.sources import SourceRepository

settings = get_settings()

log = structlog.get_logger(__name__)

async def ingest_source(ctx, source_id: str) -> None:
    """Ingest a source into the system.

    This is a placeholder for the actual ingestion logic. It should fetch the source
    data, process it, and store it in the appropriate storage or database.
    """
    # arq runs each job in its own task, and a task gets a *copy* of the context, so
    # what is bound below cannot escape into the next job. clear_contextvars() first
    # anyway: it costs nothing, and it is what keeps this correct if the job is ever
    # awaited inline — from a test, or from a future in-process caller — rather than
    # scheduled as its own task.
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(
        job_id=ctx.get("job_id"),
        job_try=ctx.get("job_try", 1),
        source_id=source_id,
    )
    started = time.perf_counter()

    # Fetch the source from the repository
    database = ctx.get("database")
    vector_store = ctx.get("vector_store")
    storage = ctx.get("storage")

    if any(component is None for component in [database, vector_store, storage]):
        log.error("ingest.context_incomplete")
        raise ValueError("One or more required components are not available in the context.")
    async with database.session() as db_session:
        source_repo = SourceRepository(db_session)
        source = await source_repo.get_source_by_id(uuid.UUID(source_id))

        if not source:
            log.error("ingest.source_missing")
            raise ValueError(f"Source with ID {source_id} not found.")

        structlog.contextvars.bind_contextvars(notebook_id=str(source.notebook_id))
        log.info("ingest.started", source_type=source.source_type.value)

        await source_repo.set_status(source, status=SourceStatus.PROCESSING)
        await db_session.commit()

        try:
            match source.source_type:
                case SourceType.PDF:
                    # TODO: Implement PDF ingestion logic
                    pass
                case SourceType.TEXT:
                    # TODO: Implement text ingestion logic
                    pass
                case SourceType.WEB:
                    # TODO: Implement web ingestion logic
                    pass
                case _:
                    raise ValueError(f"Unsupported source type: {source.source_type}")

            await source_repo.set_status(source, status=SourceStatus.PROCESSED)
            await db_session.commit()
            log.info(
                "ingest.completed",
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
        except Exception as e:
            job_try = ctx.get("job_try", 1)
            max_tries = settings.queue.max_tries
            if job_try >= max_tries:
                await source_repo.set_status(source, status=SourceStatus.FAILED)
                await db_session.commit()
                log.error(
                    "ingest.failed",
                    max_tries=max_tries,
                    duration_ms=round((time.perf_counter() - started) * 1000, 2),
                    exc_info=True,
                )
                raise e
            await db_session.commit()
            log.warning(
                "ingest.retry_scheduled",
                max_tries=max_tries,
                defer_seconds=settings.queue.retry_delay_seconds * job_try,
                exc_info=True,
            )
            raise Retry(defer=settings.queue.retry_delay_seconds * job_try) from e
