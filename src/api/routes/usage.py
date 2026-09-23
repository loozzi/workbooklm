# /src/api/routes/usage.py
"""What the LLM calls cost — per notebook, and per account (§6.2, §8.3).

Both reports read the `llm_calls` ledger through `LlmUsageReader`; they differ only
in the scope handed to it. A notebook's report is every call made in that notebook;
an account's is every call the user made, deleted notebooks included — the ledger
keeps spend after the notebook is gone (its keys are ON DELETE SET NULL), and a bill
that shrank whenever someone tidied up would be a wrong bill.

`cost_usd` is serialized as a string: it is NUMERIC in the table, and a JSON float
cannot hold a decimal amount exactly.
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Query, status
from pydantic import BaseModel
from sqlalchemy import select

from api.auth import CurrentUser, OwnedNotebook, visible_llm_calls
from api.dependencies import SessionDep
from api.errors import USAGE_INVALID_WINDOW, ApiError, ErrorResponse
from models.llm_call import LlmCall
from repo.llm_calls import LlmUsageReader, UsageGroup, UsageTotals

router = APIRouter(tags=["usage"])


class UsageFigures(BaseModel):
    """One share of the ledger. `cost_usd` covers priced calls only; a non-zero
    `unpriced_calls` means the figure is a lower bound (a model missing from the
    price table), and the report says so rather than under-reporting quietly."""

    calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal
    unpriced_calls: int

    @classmethod
    def of(cls, totals: UsageTotals, **extra: object):
        return cls(
            calls=totals.calls,
            input_tokens=totals.input_tokens,
            output_tokens=totals.output_tokens,
            cost_usd=totals.cost_usd,
            unpriced_calls=totals.unpriced_calls,
            **extra,
        )


class OperationUsage(UsageFigures):
    operation: str


class SessionUsage(UsageFigures):
    """`session_id: null` gathers deleted chats and calls made outside a chat."""

    session_id: uuid.UUID | None
    title: str | None


class NotebookUsage(UsageFigures):
    """`notebook_id: null` gathers the spend of every notebook since deleted."""

    notebook_id: uuid.UUID | None
    name: str | None


class UsageWindow(BaseModel):
    since: datetime
    until: datetime


class NotebookUsageReport(BaseModel):
    notebook_id: uuid.UUID
    window: UsageWindow
    totals: UsageFigures
    by_operation: list[OperationUsage]
    by_session: list[SessionUsage]


class AccountUsageReport(BaseModel):
    window: UsageWindow
    totals: UsageFigures
    by_notebook: list[NotebookUsage]
    by_operation: list[OperationUsage]


SinceQuery = Annotated[
    datetime | None, Query(description="ISO 8601, inclusive. Default: the start of the scope.")
]
UntilQuery = Annotated[datetime | None, Query(description="ISO 8601, exclusive. Default: now.")]


def aware(value: datetime | None) -> datetime | None:
    """A timestamp without an offset is read as UTC rather than refused: the ledger is
    stored in UTC, and a date typed into a query string rarely carries a zone."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def usage_window(since: datetime | None, until: datetime | None, start: datetime) -> UsageWindow:
    """The window to label the figures with.

    Only a bound the caller sent filters the rows (`LlmUsageReader`); an omitted one
    is echoed here as the scope's start or now, but never applied. Applied, the
    defaults would drop a row stamped a moment before the notebook's own
    `created_at` or after this process's clock — the database's clock and ours are
    not the same clock.
    """
    window = UsageWindow(
        since=aware(since) or aware(start), until=aware(until) or datetime.now(UTC)
    )
    if window.since >= window.until:
        raise ApiError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            USAGE_INVALID_WINDOW,
            "`since` must be earlier than `until`.",
        )
    return window


def _operations(groups: list[UsageGroup]) -> list[OperationUsage]:
    return [OperationUsage.of(g.totals, operation=str(g.key)) for g in groups]


@router.get(
    "/notebooks/{notebook_id}/usage",
    response_model=NotebookUsageReport,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
    },
)
async def notebook_usage(
    notebook: OwnedNotebook,
    session: SessionDep,
    since: SinceQuery = None,
    until: UntilQuery = None,
) -> NotebookUsageReport:
    """Every LLM call made in this notebook, by pipeline step and by chat."""
    window = usage_window(since, until, notebook.created_at)
    reader = LlmUsageReader(
        session,
        select(LlmCall).where(LlmCall.notebook_id == notebook.id),
        since=aware(since),
        until=aware(until),
    )
    return NotebookUsageReport(
        notebook_id=notebook.id,
        window=window,
        totals=UsageFigures.of(await reader.totals()),
        by_operation=_operations(await reader.by_operation()),
        by_session=[
            SessionUsage.of(g.totals, session_id=g.key, title=g.label)
            for g in await reader.by_session()
        ],
    )


@router.get(
    "/me/usage",
    response_model=AccountUsageReport,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
    },
)
async def account_usage(
    current_user: CurrentUser,
    session: SessionDep,
    since: SinceQuery = None,
    until: UntilQuery = None,
) -> AccountUsageReport:
    """Every LLM call the caller made, by notebook and by pipeline step."""
    window = usage_window(since, until, current_user.created_at)
    reader = LlmUsageReader(
        session, visible_llm_calls(current_user), since=aware(since), until=aware(until)
    )
    return AccountUsageReport(
        window=window,
        totals=UsageFigures.of(await reader.totals()),
        by_notebook=[
            NotebookUsage.of(g.totals, notebook_id=g.key, name=g.label)
            for g in await reader.by_notebook()
        ],
        by_operation=_operations(await reader.by_operation()),
    )
