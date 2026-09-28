# /src/repo/ingestion_job.py

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import select

from models.ingestion_job import IngestionJob, IngestionJobStatus
from repo.base import Repository


class IngestionJobRepository(Repository):
    """Reads and writes ingestion job attempts on one caller-owned session."""

    async def list_for_source(self, source_id: uuid.UUID) -> Sequence[IngestionJob]:
        """Return every attempt for a source, oldest first."""
        query = (
            select(IngestionJob)
            .where(IngestionJob.source_id == source_id)
            .order_by(IngestionJob.queued_at.asc())
        )
        result = await self.db_session.execute(query)
        return result.scalars().all()

    async def latest_for_source(self, source_id: uuid.UUID) -> IngestionJob | None:
        """Return the most recent attempt for a source, or None if none exist."""
        query = (
            select(IngestionJob)
            .where(IngestionJob.source_id == source_id)
            .order_by(IngestionJob.queued_at.desc())
            .limit(1)
        )
        result = await self.db_session.execute(query)
        return result.scalar_one_or_none()

    async def create(self, ingestion_job: IngestionJob) -> IngestionJob:
        """Insert a new attempt row. The caller commits."""
        self.db_session.add(ingestion_job)
        await self.db_session.flush()
        return ingestion_job

    async def finish(
        self,
        ingestion_job: IngestionJob,
        *,
        status: IngestionJobStatus,
        error_message: str | None = None,
        error_type: str | None = None,
    ) -> None:
        """Move one attempt's row to its outcome — `completed`, `failed`, or `dead`."""
        ingestion_job.status = status
        ingestion_job.error_message = error_message
        ingestion_job.error_type = error_type
        ingestion_job.completed_at = datetime.now(UTC)
        await self.db_session.flush()
