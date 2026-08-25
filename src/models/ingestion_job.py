# /src/models/ingestion_job.py

import enum
import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, Index, Text, desc, func
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base, enum_check_clause, enum_values


class IngestionJobStatus(enum.Enum):
    """The status of an ingestion job."""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    DEAD = "dead"


class IngestionJob(Base):
    """An ingestion job is a record of a request to ingest a source.

    The ingestion job is the unit of work for the ingestion service. A source can have
    many ingestion jobs, and an ingestion job can be shared with many sources. An
    ingestion job is the root of the hierarchy that contains sources and chat sessions.
    """

    __tablename__ = "ingestion_jobs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    source_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("sources.id", ondelete="CASCADE"), nullable=False
    )
    status: Mapped[IngestionJobStatus] = mapped_column(
        Enum(
            IngestionJobStatus,
            name="ingestion_job_status_enum",
            native_enum=False,
            length=32,
            values_callable=enum_values,
            create_constraint=False,
        ), 
        nullable=False)
    retry_count: Mapped[int] = mapped_column(nullable=False, default=0)
    max_retries: Mapped[int] = mapped_column(nullable=False, default=3)
    error_message: Mapped[str | None] = mapped_column(Text)
    queued_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_ingestion_jobs_source_id_updated_at", source_id, desc("updated_at")),
        CheckConstraint("retry_count >= 0", name="retry_count_non_negative"),
        CheckConstraint("max_retries >= 0", name="max_retries_non_negative"),
        CheckConstraint(
            enum_check_clause("status", IngestionJobStatus), 
            name="ingestion_job_status"
        ),
    )