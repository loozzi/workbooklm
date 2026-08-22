# /src/workers/ingestion_worker.py

import uuid

from arq import Retry

from config import Settings
from models.source import SourceStatus, SourceType
from repo.sources import SourceRepository

settings = Settings()

async def ingest_source(ctx, source_id: str) -> None:
    """Ingest a source into the system.

    This is a placeholder for the actual ingestion logic. It should fetch the source
    data, process it, and store it in the appropriate storage or database.
    """
    # Fetch the source from the repository
    database = ctx.get("database")
    vector_store = ctx.get("vector_store")
    storage = ctx.get("storage")

    if any(component is None for component in [database, vector_store, storage]):
        raise ValueError("One or more required components are not available in the context.")
    async with database.session() as db_session:
        source_repo = SourceRepository(db_session)
        source = await source_repo.get_source_by_id(uuid.UUID(source_id))

        if not source:
            raise ValueError(f"Source with ID {source_id} not found.")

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
        except Exception as e:
            job_try = ctx.get("job_try", 1)
            max_tries = settings.queue.max_tries
            if job_try >= max_tries:
                await source_repo.set_status(source, status=SourceStatus.FAILED)
                await db_session.commit()
                raise e
            await db_session.commit()
            raise Retry(defer=settings.queue.retry_delay_seconds * job_try) from e