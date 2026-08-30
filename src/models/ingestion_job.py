# /src/models/ingestion_job.py

import enum
import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Enum, ForeignKey, Index, String, Text, desc, func
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base, enum_check_clause, enum_values


class IngestionJobStatus(enum.StrEnum):
    """One attempt's lifecycle: `queued` -> `running` -> `completed` | `failed` | `dead`.

    `failed` is this attempt's outcome when retries remain — a new row is created for
    the next attempt. `dead` is the outcome once retries are exhausted, the terminal
    state mirroring `SourceStatus.FAILED` on the parent source (architecture.md §4.1).
    """

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    DEAD = "dead"


class IngestionJob(Base):
    """One row per ingestion *attempt* (architecture.md §4.1), not one row per source.

    Every ARQ job attempt gets its own new row rather than mutating a shared one:
    retrying in place would overwrite the first attempt's `error_message` the moment
    a second attempt ran, which is exactly the history this table exists to keep
    (D26). `retry_count` on a row is that attempt's ordinal, not a running total.

    No `TimestampMixin`, deliberately: `queued_at`/`started_at`/`completed_at` already
    cover this row's lifecycle better than a generic `created_at`/`updated_at` pair
    would — `created_at` would duplicate `queued_at`, and `updated_at` doesn't mean
    much for a row that transitions a few times then sits terminal (the same kind of
    conscious deviation D13 names elsewhere).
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
        nullable=False,
    )
    retry_count: Mapped[int] = mapped_column(nullable=False, default=0)
    max_retries: Mapped[int] = mapped_column(nullable=False, default=3)
    error_message: Mapped[str | None] = mapped_column(Text)
    # Exception class name (e.g. "LoaderError"), same convention as llm_calls.error_type
    # (§4.1) — comes free from type(exc).__name__, no hand-maintained enum to keep in sync.
    error_type: Mapped[str | None] = mapped_column(String(64))
    queued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("ix_ingestion_jobs_source_id_queued_at", source_id, desc("queued_at")),
        CheckConstraint("retry_count >= 0", name="retry_count_non_negative"),
        CheckConstraint("max_retries >= 0", name="max_retries_non_negative"),
        CheckConstraint(
            enum_check_clause("status", IngestionJobStatus), name="ingestion_job_status"
        ),
    )
