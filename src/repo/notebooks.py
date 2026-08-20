# /src/repo/notebooks.py

import uuid
from typing import Annotated

from fastapi import Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import SessionDep
from models.notebook import Notebook


class NotebookRepository:
    """Repository for managing notebooks."""

    def __init__(self, db_session: AsyncSession) -> None:
        self.db_session = db_session

    async def get_notebooks_by_user(self, user_id: uuid.UUID, limit=None, offset=None):
        """Retrieve all notebooks owned by a specific user."""
        query = select(Notebook).filter_by(user_id=user_id).order_by(Notebook.updated_at.desc())
        if limit is not None:
            query = query.limit(limit)
        if offset is not None:
            query = query.offset(offset)
        result = await self.db_session.execute(query)
        return result.scalars().all()

    async def count(self, user_id):
        """Count the number of notebooks owned by a specific user."""
        query = select(func.count()).where(
            Notebook.user_id == user_id
        )

        result = await self.db_session.execute(query)

        return result.scalar_one()

    async def create_notebook(self, user_id, name, description=None):
        """Create a new notebook for a user."""
        new_notebook = Notebook(user_id=user_id, name=name, description=description)
        self.db_session.add(new_notebook)
        await self.db_session.commit()
        return new_notebook

    async def get_notebook_by_id(self, notebook_id):
        """Retrieve a notebook by its ID."""
        query = select(Notebook).filter_by(id=notebook_id)
        # TODO: Join with other tables to get additional details
        result = await self.db_session.execute(query)
        return result.scalars().first()

    async def update_notebook(self, notebook_id, name=None, description=None):
        """Update a notebook by its ID."""
        notebook = await self.get_notebook_by_id(notebook_id)
        if not notebook:
            return None
        if name is not None:
            notebook.name = name

        notebook.description = description

        await self.db_session.commit()
        await self.db_session.refresh(notebook)
        return notebook

    async def delete_notebook(self, notebook_id):
        """Delete a notebook by its ID."""
        notebook = await self.get_notebook_by_id(notebook_id)
        if not notebook:
            return None
        await self.db_session.delete(notebook)
        await self.db_session.commit()
        return notebook


def get_notebook_repository(session: SessionDep) -> NotebookRepository:
    """Dependency to get the notebook repository."""
    return NotebookRepository(session)


NotebookDep = Annotated[NotebookRepository, Depends(get_notebook_repository)]