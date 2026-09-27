# /src/services/suggestions.py

import hashlib
import uuid
from collections.abc import Sequence

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.source import Source, SourceStatus

log = structlog.get_logger(__name__)

STARTER_JOB = "refresh_starter_questions"


def starter_fingerprint(source_ids: Sequence[uuid.UUID]) -> str:
    """Order-independent: the same set of sources is the same fingerprint."""
    joined = ",".join(sorted(str(source_id) for source_id in source_ids))
    return hashlib.sha256(joined.encode()).hexdigest()


def starter_job_id(notebook_id: uuid.UUID, fingerprint: str) -> str:
    """One queued job per notebook *state*: repeated reads of a stale notebook — a"""
    return f"starters:{notebook_id}:{fingerprint}"


async def processed_source_ids(session: AsyncSession, notebook_id: uuid.UUID) -> list[uuid.UUID]:
    """The sources a question can currently be answered from, oldest first."""
    rows = await session.execute(
        select(Source.id)
        .where(Source.notebook_id == notebook_id, Source.status == SourceStatus.PROCESSED)
        .order_by(Source.created_at, Source.id)
    )
    return list(rows.scalars().all())


async def request_starter_refresh(
    enqueue, notebook_id: uuid.UUID, fingerprint: str, *, defer_seconds: float = 0
) -> None:
    """Enqueue a regeneration. Never raises: a lost enqueue costs stale chips, and"""
    try:
        await enqueue(
            STARTER_JOB,
            notebook_id=str(notebook_id),
            _job_id=starter_job_id(notebook_id, fingerprint),
            _defer_by=defer_seconds or None,
        )
    except Exception as exc:  # noqa: BLE001 - see above
        log.warning(
            "starters.enqueue_failed",
            notebook_id=str(notebook_id),
            error_type=type(exc).__name__,
        )
