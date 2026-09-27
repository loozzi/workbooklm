# /src/repo/llm_calls.py

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Select, case, func
from sqlalchemy.ext.asyncio import AsyncSession

from models.chat import ChatSession
from models.llm_call import LlmCall, LlmCallStatus
from models.notebook import Notebook
from models.user import User
from services.llm.schemas import LLMUsage


class LlmCallRepository:
    """Batch-inserts usage records on one caller-owned session. The caller commits."""

    def __init__(self, db_session: AsyncSession) -> None:
        self.db_session = db_session

    async def add_many(
        self,
        records: Iterable[LLMUsage],
        *,
        user_id: uuid.UUID | None = None,
        answer_id: uuid.UUID | None = None,
        session_id: uuid.UUID | None = None,
        job_id: uuid.UUID | None = None,
    ) -> list[LlmCall]:
        """One row per record, flushed together — one round trip per answer or job, however
        many calls it made (§8.3).
        """
        rows = [
            LlmCall(
                user_id=user_id,
                notebook_id=record.notebook_id,
                answer_id=answer_id,
                session_id=session_id,
                job_id=job_id,
                operation=record.operation,
                provider=record.provider,
                model=record.model,
                input_tokens=record.input_tokens,
                output_tokens=record.output_tokens,
                cached_input_tokens=record.cached_input_tokens,
                cost_usd=record.cost_usd,
                pricing_version=record.pricing_version,
                latency_ms=record.latency_ms,
                status=LlmCallStatus(record.status),
                error_type=record.error_type,
                attempt=record.attempt,
            )
            for record in records
        ]
        if rows:
            self.db_session.add_all(rows)
            await self.db_session.flush()
        return rows


@dataclass(frozen=True)
class UsageTotals:
    """One group's share of the ledger."""

    calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal
    unpriced_calls: int


@dataclass(frozen=True)
class UsageGroup:
    """Totals for one key — an operation, a notebook, a session."""

    key: object
    label: str | None
    totals: UsageTotals


_MICRO = Decimal("0.000001")


def _metrics() -> list:
    return [
        func.count(LlmCall.id),
        func.coalesce(func.sum(LlmCall.input_tokens), 0),
        func.coalesce(func.sum(LlmCall.output_tokens), 0),
        func.sum(LlmCall.cost_usd),
        func.coalesce(func.sum(case((LlmCall.cost_usd.is_(None), 1), else_=0)), 0),
    ]


def quantize_cost(value: object) -> Decimal:
    """A summed `cost_usd` as the column's own decimal; NULL (nothing priced) is 0."""
    return Decimal(str(value or 0)).quantize(_MICRO)


def _totals(row: Sequence) -> UsageTotals:
    calls, input_tokens, output_tokens, cost, unpriced = row
    return UsageTotals(
        calls=int(calls),
        input_tokens=int(input_tokens),
        output_tokens=int(output_tokens),
        cost_usd=quantize_cost(cost),
        unpriced_calls=int(unpriced),
    )


class LlmUsageReader:
    """Aggregates a scope of the ledger — which rows is the caller's decision."""

    def __init__(
        self,
        db_session: AsyncSession,
        scope: Select[tuple[LlmCall]],
        *,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> None:
        self.db_session = db_session
        if since is not None:
            scope = scope.where(LlmCall.created_at >= since)
        if until is not None:
            scope = scope.where(LlmCall.created_at < until)
        self.scope = scope

    async def totals(self) -> UsageTotals:
        row = (await self.db_session.execute(self.scope.with_only_columns(*_metrics()))).one()
        return _totals(row)

    async def by_operation(self) -> list[UsageGroup]:
        query = self.scope.with_only_columns(LlmCall.operation, *_metrics()).group_by(
            LlmCall.operation
        )
        return await self._groups(query, labelled=False)

    async def by_notebook(self) -> list[UsageGroup]:
        """Per notebook, a deleted notebook's spend under `key=None` — one bucket for all of
        them, since nothing is left to tell them apart.
        """
        query = (
            self.scope.with_only_columns(LlmCall.notebook_id, Notebook.name, *_metrics())
            .outerjoin(Notebook, Notebook.id == LlmCall.notebook_id)
            .group_by(LlmCall.notebook_id, Notebook.name)
        )
        return await self._groups(query, labelled=True)

    async def by_session(self) -> list[UsageGroup]:
        """Per chat; `key=None` gathers deleted chats and calls made outside one."""
        query = (
            self.scope.with_only_columns(LlmCall.session_id, ChatSession.title, *_metrics())
            .outerjoin(ChatSession, ChatSession.id == LlmCall.session_id)
            .group_by(LlmCall.session_id, ChatSession.title)
        )
        return await self._groups(query, labelled=True)

    async def by_user(self) -> list[UsageGroup]:
        """Per account, labelled with its email; `key=None` gathers deleted accounts and the
        calls no account made (eval, CLI) — the admin report's other bucket.
        """
        query = (
            self.scope.with_only_columns(LlmCall.user_id, User.email, *_metrics())
            .outerjoin(User, User.id == LlmCall.user_id)
            .group_by(LlmCall.user_id, User.email)
        )
        return await self._groups(query, labelled=True)

    async def by_model(self) -> list[UsageGroup]:
        query = self.scope.with_only_columns(LlmCall.model, *_metrics()).group_by(LlmCall.model)
        return await self._groups(query, labelled=False)

    async def _groups(self, query: Select, *, labelled: bool) -> list[UsageGroup]:
        rows = (await self.db_session.execute(query)).all()
        groups = [
            UsageGroup(
                key=row[0],
                label=row[1] if labelled else None,
                totals=_totals(row[2:] if labelled else row[1:]),
            )
            for row in rows
        ]
        groups.sort(key=lambda g: (g.totals.cost_usd, g.totals.calls), reverse=True)
        return groups
