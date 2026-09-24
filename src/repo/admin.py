# /src/repo/admin.py
"""The cross-account reads behind `/admin/*` (§6.1–6.2).

Nothing here decides who may read it: every caller is a route that already required
`AdminUser`. The joins on `users.id` below attach a label — an owner's or an actor's
email — to rows that are all returned anyway; none of them narrows a result to a
caller, which is the comparison CLAUDE.md rule 6 keeps inside `api/auth.py`.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from models.admin_action import AdminAction, AdminActionTarget
from models.llm_call import LlmCall
from models.notebook import Notebook
from models.source import Source
from models.user import User
from repo.llm_calls import quantize_cost


@dataclass(frozen=True)
class UserOverview:
    """An account with what it holds and what it has cost, all time."""

    user: User
    notebook_count: int
    cost_usd: Decimal


@dataclass(frozen=True)
class NotebookOverview:
    notebook: Notebook
    owner_email: str
    source_count: int


@dataclass(frozen=True)
class AuditEntry:
    """`target_owner_email` is None when the target had no owner or the owner's
    account is gone (`target_owner_id` is ON DELETE SET NULL) — the row stays."""

    action: AdminAction
    admin_email: str
    target_owner_email: str | None


@dataclass(frozen=True)
class AuditFilter:
    admin_user_id: uuid.UUID | None = None
    target_type: AdminActionTarget | None = None
    target_id: uuid.UUID | None = None
    since: datetime | None = None
    until: datetime | None = None

    def conditions(self) -> list[ColumnElement[bool]]:
        conditions: list[ColumnElement[bool]] = []
        if self.admin_user_id is not None:
            conditions.append(AdminAction.admin_user_id == self.admin_user_id)
        if self.target_type is not None:
            conditions.append(AdminAction.target_type == self.target_type)
        if self.target_id is not None:
            conditions.append(AdminAction.target_id == self.target_id)
        if self.since is not None:
            conditions.append(AdminAction.created_at >= self.since)
        if self.until is not None:
            conditions.append(AdminAction.created_at < self.until)
        return conditions


class AdminReader:
    """Read-only, on one caller-owned session."""

    def __init__(self, db_session: AsyncSession) -> None:
        self.db_session = db_session

    async def users(self, only: uuid.UUID | None = None) -> list[UserOverview]:
        """Every account, oldest first — or just `only`, for a PATCH's response.

        Counts and spend are GROUP BY subqueries joined once, not correlated per
        row: the list is every account, and one aggregate pass beats one probe
        per user. Spend is all time; the usage page is where windows live.
        """
        notebooks = (
            select(Notebook.user_id.label("owner"), func.count().label("n"))
            .group_by(Notebook.user_id)
            .subquery()
        )
        spend = (
            select(LlmCall.user_id.label("owner"), func.sum(LlmCall.cost_usd).label("cost"))
            .where(LlmCall.user_id.is_not(None))
            .group_by(LlmCall.user_id)
            .subquery()
        )
        query = (
            select(User, func.coalesce(notebooks.c.n, 0), spend.c.cost)
            .outerjoin(notebooks, notebooks.c.owner == User.id)
            .outerjoin(spend, spend.c.owner == User.id)
            .order_by(User.created_at, User.id)
        )
        if only is not None:
            query = query.where(User.id == only)
        rows: Sequence = (await self.db_session.execute(query)).all()
        return [
            UserOverview(user=user, notebook_count=int(count), cost_usd=quantize_cost(cost))
            for user, count, cost in rows
        ]

    async def notebooks(self) -> list[NotebookOverview]:
        """Every notebook with its owner, most recently changed first."""
        sources = (
            select(Source.notebook_id.label("notebook"), func.count().label("n"))
            .group_by(Source.notebook_id)
            .subquery()
        )
        query = (
            select(Notebook, User.email, func.coalesce(sources.c.n, 0))
            .join(User, User.id == Notebook.user_id)
            .outerjoin(sources, sources.c.notebook == Notebook.id)
            .order_by(Notebook.updated_at.desc(), Notebook.id.desc())
        )
        rows: Sequence = (await self.db_session.execute(query)).all()
        return [
            NotebookOverview(notebook=notebook, owner_email=email, source_count=int(count))
            for notebook, email, count in rows
        ]

    async def audit(self, flt: AuditFilter, *, limit: int) -> tuple[int, list[AuditEntry]]:
        """One page of the log, newest first, and how many rows the filter matches.

        The count uses the same conditions as the page, so `total` can never
        disagree with the rows it describes.
        """
        conditions = flt.conditions()
        total = await self.db_session.scalar(
            select(func.count()).select_from(AdminAction).where(*conditions)
        )
        actor = aliased(User)
        owner = aliased(User)
        query = (
            select(AdminAction, actor.email, owner.email)
            .join(actor, actor.id == AdminAction.admin_user_id)
            .outerjoin(owner, owner.id == AdminAction.target_owner_id)
            .where(*conditions)
            .order_by(AdminAction.created_at.desc(), AdminAction.id.desc())
            .limit(limit)
        )
        rows: Sequence = (await self.db_session.execute(query)).all()
        entries = [
            AuditEntry(action=action, admin_email=admin_email, target_owner_email=owner_email)
            for action, admin_email, owner_email in rows
        ]
        return int(total or 0), entries
