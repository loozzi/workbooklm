# /src/repo/notebooks.py
"""Notebook persistence: queries and paging, nothing else.

Two responsibilities are deliberately *not* here:

- **Who may see what.** The scope arrives as a Select built by `api.auth`, so both
  halves of ownership — "may I open this one" and "which ones are mine" — stay in
  the one file that a reader greps when sharing lands.
- **Committing.** Every method flushes; the handler commits. That is what lets a
  delete and its audit row land in a single transaction, and it keeps a failure
  after the write from leaving a committed change behind a 500.
"""

import uuid
from collections.abc import Mapping, Sequence
from typing import Annotated, Any

from fastapi import Depends
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import SessionDep
from models.notebook import Notebook


class NotebookRepository:
    """Reads and writes notebooks on one caller-owned session."""

    def __init__(self, db_session: AsyncSession) -> None:
        self.db_session = db_session

    async def list_page(
        self, scope: Select[tuple[Notebook]], *, limit: int, offset: int
    ) -> Sequence[Notebook]:
        """One page of `scope`, newest first.

        The id is a tiebreak, not decoration: `updated_at` alone leaves rows written
        in the same clock tick in an undefined order, and LIMIT/OFFSET over an
        unstable sort returns some rows twice and skips others entirely. The sort
        also matches ix_notebooks_user_id_updated_at, so this stays an index scan.
        """
        query = (
            scope.order_by(Notebook.updated_at.desc(), Notebook.id.desc())
            .limit(limit)
            .offset(offset)
        )
        result = await self.db_session.execute(query)
        return result.scalars().all()

    async def count(self, scope: Select[tuple[Notebook]]) -> int:
        """How many rows `scope` matches, ignoring paging.

        Counted over the scope as a subquery rather than by rebuilding the filter, so
        the total can never disagree with the page it describes.
        """
        query = select(func.count()).select_from(scope.order_by(None).subquery())
        result = await self.db_session.execute(query)
        return result.scalar_one()

    async def create(
        self, *, user_id: uuid.UUID, name: str, description: str | None
    ) -> Notebook:
        """Insert a notebook. The caller commits."""
        notebook = Notebook(user_id=user_id, name=name, description=description)
        self.db_session.add(notebook)
        # Flush, not commit: the INSERT goes out now — which is what brings the
        # server-side created_at/updated_at back — but the transaction stays open.
        await self.db_session.flush()
        return notebook

    async def update(self, notebook: Notebook, changes: Mapping[str, Any]) -> Notebook:
        """Apply `changes` to an already-loaded notebook. The caller commits.

        Takes a mapping rather than keyword arguments so that "field absent" and
        "field set to null" stay distinguishable: the handler builds it with
        `exclude_unset=True`, and a key that is not in it is not touched.
        """
        for field, value in changes.items():
            setattr(notebook, field, value)
        await self.db_session.flush()
        return notebook

    async def delete(self, notebook: Notebook) -> None:
        """Delete an already-loaded notebook. The caller commits.

        Takes the object rather than an id because `OwnedNotebook` has already loaded
        it — re-fetching would be a second query for a row we are holding.
        """
        await self.db_session.delete(notebook)
        await self.db_session.flush()


def get_notebook_repository(session: SessionDep) -> NotebookRepository:
    """Dependency to get the notebook repository."""
    return NotebookRepository(session)


NotebookDep = Annotated[NotebookRepository, Depends(get_notebook_repository)]
