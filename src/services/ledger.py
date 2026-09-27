# /src/services/ledger.py

import uuid
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from repo.llm_calls import LlmCallRepository
from services.llm.schemas import LLMUsage

log = structlog.get_logger(__name__)


async def record_usage(
    open_session: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    records: Sequence[LLMUsage],
    **ids: uuid.UUID | None,
) -> None:
    """Batch-insert usage into `llm_calls` (§8.3). Never raises: a lost batch fails nothing."""
    if not records:
        return
    try:
        async with open_session() as session:
            await LlmCallRepository(session).add_many(list(records), **ids)
            await session.commit()
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "llm_calls.write_failed",
            error_type=type(exc).__name__,
            calls=len(records),
            **{name: str(value) for name, value in ids.items() if value is not None},
        )
