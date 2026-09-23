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
        """One page of `scope`, most recently used first, each with its last activity.

        "Used" means chatted in: the newest `chat_sessions.updated_at`, which every
        question and answer bumps (`ChatRepository.append_question`). Not the
        notebook's own `updated_at` — that moves only on a rename, so ordering by it
        kept a notebook asked in a minute ago under one renamed last week. A notebook
        with no chat yet falls back to `created_at`, not `updated_at`, for the same
        reason: editing a description is not using the notebook.

        A correlated subquery rather than a join + GROUP BY: it leaves `scope` —
        which auth.py builds — untouched, and each lookup is one probe of
        ix_chat_sessions_notebook_id_updated_at. The sort itself is computed, so it
        no longer rides ix_notebooks_user_id_updated_at; one user's notebooks are a
        few dozen rows, and sorting them is cheaper than a column to keep in sync.

        The id is a tiebreak, not decoration: rows with the same timestamp come back
        in an undefined order otherwise, and LIMIT/OFFSET over an unstable sort
        returns some rows twice and skips others entirely.
        """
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
