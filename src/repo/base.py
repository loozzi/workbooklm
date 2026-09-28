# /src/repo/base.py

from typing import Annotated, Any

from fastapi import Depends
from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import SessionDep


class Repository:
    """Queries on one caller-owned session. Methods flush; the caller commits."""

    def __init__(self, db_session: AsyncSession) -> None:
        self.db_session = db_session

    async def count(self, scope: Select) -> int:
        """How many rows `scope` matches, ignoring paging."""
        query = select(func.count()).select_from(scope.order_by(None).subquery())
        return (await self.db_session.execute(query)).scalar_one()


def repository_dep[R: Repository](cls: type[R]) -> Any:
    """`Annotated[cls, Depends(...)]`: a `cls` on the request's session."""

    def provide(session: SessionDep) -> R:
        return cls(session)

    return Annotated[cls, Depends(provide)]
