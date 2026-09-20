# /src/repo/sources.py
"""
Repository for Source objects.

Two responsibilities are deliberately *not* here:

- **Who may see what.** The scope arrives as a Select built by `api.auth`, so both
  halves of ownership — "may I open this one" and "which ones are mine" — stay in
  the one file that a reader greps when sharing lands.
- **Committing.** Every method flushes; the handler commits. That is what lets a
  delete and its audit row land in a single transaction, and it keeps a failure
  after the write from leaving a committed change behind a 500.
"""

import uuid
from collections.abc import Sequence
from typing import Annotated, Any

from fastapi import Depends
from sqlalchemy import Row, Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import SessionDep
from models.notebook import Notebook
from models.source import Source, SourceStatus


class SourceRepository:
    """Reads and writes sources on one caller-owned session."""

    def __init__(self, db_session: AsyncSession) -> None:
        self.db_session = db_session

    async def list_page(
        self, scope: Select[tuple[Source]], *, limit: int, offset: int
    ) -> Sequence[Source]:
        """One page of `scope`, newest first.

        The id is a tiebreak, not decoration: `updated_at` alone leaves rows written
        in the same clock tick in an undefined order, and LIMIT/OFFSET over an
        unstable sort returns some rows twice and skips others entirely. The sort
        also matches ix_sources_notebook_id_updated_at, so this stays an index scan.
        """
        query = (
            scope.order_by(Source.updated_at.desc(), Source.id.desc())
            .limit(limit)
            .offset(offset)
        )
        result = await self.db_session.execute(query)
        return result.scalars().all()

    async def get_by_id(
        self, scope: Select[tuple[Source]], source_id: uuid.UUID
    ) -> Source | None:
        """Return the source with the given ID, or None if not found or not visible.

        The `scope` is a Select that already filters to the caller's notebook(s).
        """
        query = scope.where(Source.id == source_id)
        result = await self.db_session.execute(query)
        return result.scalar_one_or_none()

    async def get_source_by_id(self, source_id: uuid.UUID) -> Source | None:
        """Return the source with the given ID, or None if not found."""
        query = select(Source).where(Source.id == source_id)
        result = await self.db_session.execute(query)
        return result.scalar_one_or_none()

    def in_notebook(self, notebook_id: uuid.UUID) -> Select[tuple[Source]]:
        """The sources of one notebook, as a statement for `list_page`/`count`.

        No ownership decision here, and none needed: a caller reaches this only
        through `OwnedNotebook`, which has already answered "is this notebook
        yours?". `notebook_id` is not an owner column (D18) — it is the scope that
        inherits from one — so building it outside auth.py keeps the greppable
        user_id rule intact.
        """
        return select(Source).where(Source.notebook_id == notebook_id)

    async def status_rows(self, notebook_id: uuid.UUID) -> Sequence[Row[Any]]:
        """Just the columns a poller needs, for every source in a notebook.

        Five columns rather than whole ORM objects: this is the one endpoint a
        frontend calls on a timer, so it must not drag `metadata_json` and every
        other wide column across the wire once a second. Unpaged on purpose — the
        caller is watching the whole notebook settle, and a paged poll could show
        "done" while a source on page 2 was still processing.
        """
        query = (
            select(
                Source.id,
                Source.status,
                Source.chunk_count,
                Source.error_message,
                Source.updated_at,
            )
            .where(Source.notebook_id == notebook_id)
            .order_by(Source.updated_at.desc(), Source.id.desc())
        )
        result = await self.db_session.execute(query)
        return result.all()

    async def list_for_notebook(self, notebook_id: uuid.UUID) -> Sequence[Source]:
        """Return all sources for a notebook, newest first.

        Unpaged: for the worker and the CLI, which want the whole notebook. The API
        lists through `in_notebook` + `list_page` so an enormous notebook cannot be
        asked for in one response.
        """
        query = (
            select(Source)
            .join(Notebook, Notebook.id == Source.notebook_id)
            .where(Notebook.id == notebook_id)
            .order_by(Source.updated_at.desc(), Source.id.desc())
        )
        result = await self.db_session.execute(query)
        return result.scalars().all()

    async def delete(self, source: Source, session: AsyncSession) -> None:
        """Delete a source. The caller commits."""
        await session.delete(source)
        await session.flush()

    async def count(self, scope: Select[tuple[Source]]) -> int:
        """How many rows `scope` matches, ignoring paging.

        Counted over the scope as a subquery rather than by rebuilding the filter, so
        the total can never disagree with the page it describes.
        """
        query = select(func.count()).select_from(scope.order_by(None).subquery())
        result = await self.db_session.execute(query)
        return result.scalar_one()

    async def count_for_notebook(self, notebook_id: uuid.UUID) -> int:
        """How many sources belong to a notebook, ignoring paging."""
        query = select(func.count()).select_from(
            select(Source.id)
            .where(Source.notebook_id == notebook_id)
            .order_by(None)
            .subquery()
        )
        result = await self.db_session.execute(query)
        return result.scalar_one()

    async def is_duplicated(
            self, 
            notebook_id: uuid.UUID, 
            content_hash: str
        ) -> bool:
        """Return True if a source with the same content hash already exists for the notebook."""
        query = select(func.count()).select_from(
            select(Source.id)
            .where(Source.notebook_id == notebook_id, Source.content_hash == content_hash)
            .order_by(None)
            .subquery()
        )
        result = await self.db_session.execute(query)
        return result.scalar_one() > 0

    async def find_by_content_hash(
            self, notebook_id: uuid.UUID, 
            content_hash: str
        ) -> Source | None:
        """Return the source with the given content hash, or None if not found."""
        query = select(Source).where(
            Source.notebook_id == notebook_id, 
            Source.content_hash == content_hash
        )
        result = await self.db_session.execute(query)
        return result.scalar_one_or_none()

    async def create_pending(
            self, 
            *, 
            source_id: uuid.UUID, 
            notebook_id: uuid.UUID, 
            filename: str, 
            source_type: str, 
            content_hash: str, 
            file_size_bytes: int, 
            storage_key: str
        ) -> Source:
        """Insert a source in PENDING status. The caller commits."""
        source = Source(
            id=source_id,
            notebook_id=notebook_id,
            filename=filename,
            source_type=source_type,
            content_hash=content_hash,
            file_size_bytes=file_size_bytes,
            storage_key=storage_key,
            status=SourceStatus.PENDING,
        )
        self.db_session.add(source)
        # Flush, not commit: the INSERT goes out now — which is what brings the
        # server-side created_at/updated_at back — but the transaction stays open.
        await self.db_session.flush()
        return source

    async def set_status(
        self, source: Source, status: SourceStatus, *, error_message: str | None = None
    ) -> None:
        """Change a source's status. The caller commits."""
        source.status = status
        source.error_message = error_message
        await self.db_session.flush()

    async def record_archive(
        self,
        source: Source,
        *,
        storage_key: str,
        file_size_bytes: int,
        metadata: dict,
    ) -> None:
        """Point a web source at the page the worker just archived. The caller commits.

        Only the URL path reaches this: `POST /notebooks/{id}/add-url` writes the row
        with `file_size_bytes = 0` and a reserved `storage_key` that has no object
        behind it, because the fetch happens in the worker (architecture.md §9.1).
        Correcting the key here is safe precisely because nothing may read it while
        the source is still `pending`/`processing`.
        """
        source.storage_key = storage_key
        source.file_size_bytes = file_size_bytes
        await self.merge_metadata(source, metadata)

    async def record_chunks(self, source: Source, *, chunk_count: int) -> None:
        """Record how many chunks a source produced. The caller commits."""
        source.chunk_count = chunk_count
        await self.db_session.flush()

    async def merge_metadata(self, source: Source, metadata: dict) -> None:
        """Merge keys into `metadata_json`. The caller commits.

        Assigns a NEW dict rather than mutating the existing one: the column is a
        plain JSON type, not `MutableDict`, so SQLAlchemy detects an assignment and
        would never notice an in-place `update()` — the write would simply vanish at
        flush time with no error anywhere.
        """
        source.metadata_json = {**(source.metadata_json or {}), **metadata}
        await self.db_session.flush()


def get_source_repository(session: SessionDep) -> SourceRepository:
    """A dependency that yields a SourceRepository on the caller's session."""
    return SourceRepository(session)


SourceDep = Annotated[SourceRepository, Depends(get_source_repository)]
