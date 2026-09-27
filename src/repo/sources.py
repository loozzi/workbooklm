# /src/repo/sources.py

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
        """One page of `scope`, newest first."""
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
        """Return the source with the given ID, or None if not found or not visible."""
        query = scope.where(Source.id == source_id)
        result = await self.db_session.execute(query)
        return result.scalar_one_or_none()

    async def get_source_by_id(self, source_id: uuid.UUID) -> Source | None:
        """Return the source with the given ID, or None if not found."""
        query = select(Source).where(Source.id == source_id)
        result = await self.db_session.execute(query)
        return result.scalar_one_or_none()

    def in_notebook(self, notebook_id: uuid.UUID) -> Select[tuple[Source]]:
        """The sources of one notebook, as a statement for `list_page`/`count`."""
        return select(Source).where(Source.notebook_id == notebook_id)

    async def status_rows(self, notebook_id: uuid.UUID) -> Sequence[Row[Any]]:
        """Just the columns a poller needs, for every source in a notebook."""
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
        """Return all sources for a notebook, newest first."""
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
        """How many rows `scope` matches, ignoring paging."""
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
        """Point a web source at the page the worker just archived."""
        source.storage_key = storage_key
        source.file_size_bytes = file_size_bytes
        await self.merge_metadata(source, metadata)

    async def record_chunks(self, source: Source, *, chunk_count: int) -> None:
        """Record how many chunks a source produced. The caller commits."""
        source.chunk_count = chunk_count
        await self.db_session.flush()

    async def merge_metadata(self, source: Source, metadata: dict) -> None:
        """Merge keys into `metadata_json`."""
        source.metadata_json = {**(source.metadata_json or {}), **metadata}
        await self.db_session.flush()


def get_source_repository(session: SessionDep) -> SourceRepository:
    """A dependency that yields a SourceRepository on the caller's session."""
    return SourceRepository(session)


SourceDep = Annotated[SourceRepository, Depends(get_source_repository)]
