# /src/services/ledger.py

import uuid
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from repo.llm_calls import LlmCallRepository
from services.llm.schemas import LLMUsage

log = structlog.get_logger(__name__)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


async def best_effort(
    open_session: SessionFactory,
    write: Callable[[AsyncSession], Awaitable[object]],
    failure: str,
    **log_fields: object,
) -> None:
    """Run one write in its own transaction. Never raises: a lost write fails nothing."""
    try:
        async with open_session() as session:
            await write(session)
            await session.commit()
    except Exception as exc:  # noqa: BLE001
        log.warning(failure, error_type=type(exc).__name__, **log_fields)


async def record_usage(
    open_session: SessionFactory, records: Sequence[LLMUsage], **ids: uuid.UUID | None
) -> None:
    """Batch-insert usage into `llm_calls` (§8.3)."""
    if records:
        await best_effort(
            open_session,
            lambda session: LlmCallRepository(session).add_many(list(records), **ids),
            "llm_calls.write_failed",
            calls=len(records),
            **{name: str(value) for name, value in ids.items() if value is not None},
        )
