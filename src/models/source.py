# /src/models/source.py

import enum
import uuid

from sqlalchemy import CheckConstraint, Enum, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from models.base import JSON_LIST, Base, TimestampMixin, enum_values


class SourceType(enum.StrEnum):
    """The type of source document ingested into a notebook.

    The values are used in the database and in the API, so they are not arbitrary.
    """

    PDF = "pdf"
    DOCX = "docx"
    TXT = "txt"
    CSV = "csv"
    JSON = "json"
    WEB = "web"
    TEXT = "text"
    

class SourceStatus(enum.StrEnum):
    """The status of a source document in the ingestion pipeline.

    The values are used in the database and in the API, so they are not arbitrary.
    """

    PENDING = "pending"
    PROCESSING = "processing"
    PROCESSED = "processed"
    FAILED = "failed"


class Source(TimestampMixin, Base):
    """
    A source document ingested into a notebook.
    """
    __tablename__ = "sources"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    notebook_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("notebooks.id", ondelete="CASCADE"), 
        nullable=False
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
        nullable=False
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
            create_constraint=False
        ), 
        nullable=False, 
        default=SourceStatus.PENDING
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    chunk_count: Mapped[int] = mapped_column(nullable=False, default=0)
    metadata_json: Mapped[dict] = mapped_column(JSON_LIST, nullable=True, default=dict)

    __table_args__ = (
        CheckConstraint("file_size_bytes >= 0", name="check_file_size_non_negative"),
        CheckConstraint("chunk_count >= 0", name="check_chunk_count_non_negative"),
        Index("ix_sources_notebook_id_status", "notebook_id", "status"),
        CheckConstraint(
            "status IN ('pending', 'processing', 'processed', 'failed')", 
            name="check_status_valid"
        ),
        CheckConstraint(
            "source_type IN ('pdf', 'docx', 'txt', 'csv', 'json', 'web', 'text')", 
            name="check_source_type_valid"
        ),
        UniqueConstraint("notebook_id", "content_hash", name="notebook_content_hash"),
    )
