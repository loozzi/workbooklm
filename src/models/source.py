# /src/models/source.py

import enum
import uuid
from pathlib import Path

from sqlalchemy import CheckConstraint, Enum, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from models.base import (
    JSON_LIST,
    Base,
    TimestampMixin,
    enum_check_clause,
    enum_values,
)


class SourceType(enum.StrEnum):
    """What kind of content a source holds — and therefore which loader reads it."""

    PDF = "pdf"
    WEB = "web"
    TEXT = "text"


EXTENSION_TO_SOURCE_TYPE: dict[str, SourceType] = {
    ".pdf": SourceType.PDF,
    ".txt": SourceType.TEXT,
    ".md": SourceType.TEXT,
    ".markdown": SourceType.TEXT,
}


def source_type_for_filename(filename: str | None) -> SourceType | None:
    """The source type implied by a filename, or None if the format is unsupported."""
    if not filename:
        return None
    return EXTENSION_TO_SOURCE_TYPE.get(Path(filename).suffix.lower())


class SourceStatus(enum.StrEnum):
    """Where a source is in the ingestion pipeline."""

    PENDING = "pending"
    PROCESSING = "processing"
    PROCESSED = "processed"
    FAILED = "failed"


class Source(TimestampMixin, Base):
    """One ingested document inside a notebook."""

    __tablename__ = "sources"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    notebook_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("notebooks.id", ondelete="CASCADE"),
        nullable=False,
    )
    filename: Mapped[str] = mapped_column(String(500), nullable=False)
    source_type: Mapped[SourceType] = mapped_column(
        Enum(
            SourceType,
            name="source_type_enum",
            native_enum=False,
            length=32,
            values_callable=enum_values,
            create_constraint=False,
        ),
        nullable=False,
    )
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(nullable=False)
    storage_key: Mapped[str] = mapped_column(String(500), nullable=False)
    status: Mapped[SourceStatus] = mapped_column(
        Enum(
            SourceStatus,
            name="source_status_enum",
            native_enum=False,
            length=32,
            values_callable=enum_values,
            create_constraint=False,
        ),
        nullable=False,
        default=SourceStatus.PENDING,
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    chunk_count: Mapped[int] = mapped_column(nullable=False, default=0)
    metadata_json: Mapped[dict] = mapped_column(JSON_LIST, nullable=True, default=dict)

    @property
    def title(self) -> str | None:
        """A web page's own title, recorded by the worker at fetch time; else None."""
        return (self.metadata_json or {}).get("title")

    __table_args__ = (
        CheckConstraint("file_size_bytes >= 0", name="file_size_non_negative"),
        CheckConstraint("chunk_count >= 0", name="chunk_count_non_negative"),
        CheckConstraint(enum_check_clause("status", SourceStatus), name="source_status"),
        CheckConstraint(enum_check_clause("source_type", SourceType), name="source_type"),
        UniqueConstraint("notebook_id", "content_hash", name="notebook_content_hash"),
        Index("ix_sources_notebook_id_status", "notebook_id", "status"),
        Index("ix_sources_notebook_id_updated_at", "notebook_id", "updated_at", "id"),
    )
