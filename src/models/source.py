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
    """What kind of content a source holds — and therefore which loader reads it.

    Short internal codes, not MIME types. Three reasons the distinction matters:

    - This column selects the loader and chunker (architecture.md §4.1). There are
      three loaders — pdf, text, web — so a vocabulary wider than three describes
      states the pipeline cannot process.
    - A MIME type is whatever the client *claimed* the bytes were. It is unverified,
      varies by browser, and would make a client-supplied string the database's
      vocabulary.
    - `web` sources arrive by URL submission (UC-1b), which carries no file and no
      Content-Type at all. A MIME-valued enum has no way to spell the one case it
      exists for.

    The mapping from what a client actually sends (a filename) to one of these codes
    is EXTENSION_TO_SOURCE_TYPE below — one lookup, rather than a second list of
    accepted types that can drift out of step with this one.
    """

    PDF = "pdf"
    WEB = "web"
    TEXT = "text"


# Filename suffix -> source type. The set of keys *is* the set of uploadable
# formats: adding a format means adding a loader and an entry here, so an extension
# can never be accepted for which nothing downstream exists.
#
# `web` is deliberately absent. It has no extension because it never arrives as a
# file — it is set by the URL submission path.
EXTENSION_TO_SOURCE_TYPE: dict[str, SourceType] = {
    ".pdf": SourceType.PDF,
    ".txt": SourceType.TEXT,
    ".md": SourceType.TEXT,
    ".markdown": SourceType.TEXT,
}


def source_type_for_filename(filename: str | None) -> SourceType | None:
    """The source type implied by a filename, or None if the format is unsupported.

    Derived from the extension rather than from the upload's Content-Type header,
    which is client-supplied and unverifiable. Callers turn None into the 422.
    """
    if not filename:
        return None
    return EXTENSION_TO_SOURCE_TYPE.get(Path(filename).suffix.lower())


class SourceStatus(enum.StrEnum):
    """Where a source is in the ingestion pipeline.

    `pending` is the state the upload endpoint writes and the state a stalled source
    is recognised by: a background sweep re-enqueues sources left pending when the
    enqueue after the commit failed (design.md UC-1a, E2).
    """

    PENDING = "pending"
    PROCESSING = "processing"
    PROCESSED = "processed"
    FAILED = "failed"


class Source(TimestampMixin, Base):
    """One ingested document inside a notebook.

    Everything about a source is scoped by `notebook_id`, which is the only ownership
    column in the system (D18) — including the uniqueness of `content_hash`, which is
    per notebook rather than global so two users may hold the same document.

    The row and the bytes are separate: the file itself lives in object storage under
    `storage_key`, written *before* this row is committed, so a failure between the
    two leaves an invisible orphan blob rather than a visible row pointing at nothing.
    """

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
        """A web page's own title, recorded by the worker at fetch time; else None.

        Not a rename of `filename`: for a web source that column is the URL the
        worker fetches again on re-ingest (D22-D24), so the name a person reads has
        to live beside it. In `metadata_json` rather than a column because nothing
        queries on it, and a source added before the worker recorded titles simply
        has none until it is re-ingested.
        """
        return (self.metadata_json or {}).get("title")

    __table_args__ = (
        CheckConstraint("file_size_bytes >= 0", name="file_size_non_negative"),
        CheckConstraint("chunk_count >= 0", name="chunk_count_non_negative"),
        # Built from the enums, never hand-typed: a literal IN (...) list is a copy
        # of the vocabulary that nothing keeps in sync, and it drifts the first time
        # a member is added — leaving Python happy to write a value the database
        # rejects at INSERT time.
        CheckConstraint(enum_check_clause("status", SourceStatus), name="source_status"),
        CheckConstraint(enum_check_clause("source_type", SourceType), name="source_type"),
        # Per notebook, not global. A global unique on content_hash would let one
        # user's upload block every other user's, and hand a stranger's source id to
        # the duplicate check.
        UniqueConstraint("notebook_id", "content_hash", name="notebook_content_hash"),
        Index("ix_sources_notebook_id_status", "notebook_id", "status"),
        # The source list's sort, not decoration. Every listing is
        # `WHERE notebook_id = ? ORDER BY updated_at DESC, id DESC` under
        # LIMIT/OFFSET, and without this the database sorts the whole notebook
        # on every page. `id` is in the index because it is the tiebreak: an
        # index that stops at updated_at leaves rows written in the same clock
        # tick unordered, which is what makes an OFFSET page repeat one row and
        # skip another. Stored ascending even though the query reads descending
        # — both keys are reversed together, so Postgres and SQLite walk this
        # index backwards rather than needing a DESC copy of it.
        Index("ix_sources_notebook_id_updated_at", "notebook_id", "updated_at", "id"),
    )
