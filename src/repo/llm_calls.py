# /src/repo/llm_calls.py
"""Writing the cost ledger (§4.1, §8.3).

The records arrive as `LLMUsage` objects from `services/llm/` — the shape `rag/` can
produce without knowing a database exists (D14). The linkage only the caller knows at
write time (`user_id`, `message_id`, `job_id`) is passed alongside, not stamped on the
records, because the same batch goes to one message or one job as a whole.
"""

import uuid
from collections.abc import Iterable

from sqlalchemy.ext.asyncio import AsyncSession

from models.llm_call import LlmCall, LlmCallStatus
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
        message_id: uuid.UUID | None = None,
        job_id: uuid.UUID | None = None,
    ) -> list[LlmCall]:
        """One row per record, flushed together — one round trip per answer or job,
        however many calls it made (§8.3)."""
        rows = [
            LlmCall(
                user_id=user_id,
                notebook_id=record.notebook_id,
                message_id=message_id,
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
