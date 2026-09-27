# /src/repo/notebooks.py

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Annotated, Any

from fastapi import Depends
from sqlalchemy import ColumnElement, Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import SessionDep
from models.chat import ChatSession
from models.notebook import Notebook


def _last_active() -> ColumnElement[datetime]:
    """When the notebook was last chatted in, else when it was created."""
    last_session = (
        select(func.max(ChatSession.updated_at))
        .where(ChatSession.notebook_id == Notebook.id)
        .correlate(Notebook)
        .scalar_subquery()
    )
    return func.coalesce(last_session, Notebook.created_at)


class NotebookRepository:
    """Reads and writes notebooks on one caller-owned session."""

    def __init__(self, db_session: AsyncSession) -> None:
        self.db_session = db_session

    async def list_page(
        self, scope: Select[tuple[Notebook]], *, limit: int, offset: int
    ) -> Sequence[tuple[Notebook, datetime]]:
        """One page of `scope`, most recently used first, each with its last activity."""
        last_active = _last_active().label("last_active_at")
        query = (
            scope.add_columns(last_active)
            .order_by(last_active.desc(), Notebook.id.desc())
            .limit(limit)
            .offset(offset)
        )
        result = await self.db_session.execute(query)
        return [(notebook, active) for notebook, active in result.all()]

    async def count(self, scope: Select[tuple[Notebook]]) -> int:
        """How many rows `scope` matches, ignoring paging."""
        query = select(func.count()).select_from(scope.order_by(None).subquery())
        result = await self.db_session.execute(query)
        return result.scalar_one()

    async def create(
        self, *, user_id: uuid.UUID, name: str, description: str | None
    ) -> Notebook:
        """Insert a notebook. The caller commits."""
        notebook = Notebook(user_id=user_id, name=name, description=description)
        self.db_session.add(notebook)
        await self.db_session.flush()
        return notebook

    async def update(self, notebook: Notebook, changes: Mapping[str, Any]) -> Notebook:
        """Apply `changes` to an already-loaded notebook."""
        for field, value in changes.items():
            setattr(notebook, field, value)
        await self.db_session.flush()
        return notebook

    async def delete(self, notebook: Notebook) -> None:
        """Delete an already-loaded notebook."""
        await self.db_session.delete(notebook)
        await self.db_session.flush()


def get_notebook_repository(session: SessionDep) -> NotebookRepository:
    """Dependency to get the notebook repository."""
    return NotebookRepository(session)


NotebookDep = Annotated[NotebookRepository, Depends(get_notebook_repository)]
