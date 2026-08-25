# /tests/unit/workers/test_ingestion_worker.py
"""ingest_source never leaves a source stuck in `processing` (job-status-tracking.md §5).

The worker's match statement has no real loader wired in yet (every case is a TODO
placeholder), so there is no way to trigger a LoaderError through a genuinely corrupt
PDF today — that lands with the ingestion-pipeline wiring, a separate task. What these
tests exercise instead is the taxonomy itself: `SourceRepository.set_status` is
monkeypatched to raise at the point in the try block where real ingestion work will
eventually happen, which is enough to drive every branch the worker's except clauses
actually contain. Assertions check terminal *status*, per §5 — there is no HTTP
response in this code path to assert against at all.
"""

import uuid
from collections.abc import Awaitable, Callable

import pytest
from arq import Retry
from sqlalchemy.ext.asyncio import AsyncSession

from models.ingestion_job import IngestionJobStatus
from models.notebook import Notebook
from models.source import Source, SourceStatus, SourceType
from models.user import User
from rag.schemas import LoaderError
from repo.ingestion_job import IngestionJobRepository
from repo.sources import SourceRepository
from workers.ingestion_worker import ingest_source


class FakeDatabase:
    """Stands in for the worker's `database` context — hands back the test's own
    session so assertions and the worker share one transaction, the same session
    the `session` fixture in `tests/conftest.py` is used everywhere else."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def session(self) -> "FakeDatabase":
        return self

    async def __aenter__(self) -> AsyncSession:
        return self._session

    async def __aexit__(self, *exc_info: object) -> None:
        return None


async def make_source(session: AsyncSession) -> Source:
    user = User(firebase_uid="dev:test", email="test@example.com")
    session.add(user)
    await session.flush()

    notebook = Notebook(user_id=user.id, name="Test notebook")
    session.add(notebook)
    await session.flush()

    source = Source(
        notebook_id=notebook.id,
        filename="notes.txt",
        source_type=SourceType.TEXT,
        content_hash="a" * 64,
        file_size_bytes=10,
        storage_key="sources/notes.txt",
        status=SourceStatus.PENDING,
    )
    session.add(source)
    await session.flush()
    return source


def raise_on_processed(
    exc: Exception,
) -> Callable[..., Awaitable[None]]:
    """A `SourceRepository.set_status` replacement that fails only for the call
    marking the source PROCESSED — the point where real ingestion work (parse,
    chunk, embed) will eventually sit in the try block."""
    real_set_status = SourceRepository.set_status

    async def patched(self: SourceRepository, source: Source, status: SourceStatus, **kwargs):
        if status is SourceStatus.PROCESSED:
            raise exc
        return await real_set_status(self, source, status, **kwargs)

    return patched


def ctx_for(session: AsyncSession, *, job_try: int) -> dict:
    return {
        "database": FakeDatabase(session),
        "vector_store": object(),
        "storage": object(),
        "job_try": job_try,
        "job_id": "job-1",
    }


async def test_a_loader_error_ends_dead_with_no_retry_and_a_readable_reason(session, monkeypatch):
    source = await make_source(session)
    monkeypatch.setattr(
        SourceRepository, "set_status", raise_on_processed(LoaderError("corrupt PDF: no pages"))
    )

    # LoaderError is terminal on the first attempt too — no Retry, regardless of job_try.
    await ingest_source(ctx_for(session, job_try=1), str(source.id))

    await session.refresh(source)
    assert source.status == SourceStatus.FAILED
    assert source.error_message == "corrupt PDF: no pages"

    job = await IngestionJobRepository(session).latest_for_source(source.id)
    assert job is not None
    assert job.status == IngestionJobStatus.DEAD
    assert job.error_type == "LoaderError"
    assert job.completed_at is not None


async def test_an_infra_error_retries_without_leaving_the_source_stuck(session, monkeypatch):
    source = await make_source(session)
    monkeypatch.setattr(
        SourceRepository, "set_status", raise_on_processed(RuntimeError("upstream unavailable"))
    )

    with pytest.raises(Retry):
        await ingest_source(ctx_for(session, job_try=1), str(source.id))

    await session.refresh(source)
    # Retries remain: the source stays PROCESSING, not FAILED — only the final
    # attempt (job_try >= max_tries) is allowed to move the source itself.
    assert source.status == SourceStatus.PROCESSING

    job = await IngestionJobRepository(session).latest_for_source(source.id)
    assert job is not None
    assert job.status == IngestionJobStatus.FAILED
    assert job.retry_count == 1
    assert job.error_type == "RuntimeError"
    assert job.completed_at is not None


async def test_exhausting_retries_ends_the_source_failed_with_a_readable_reason(
    session, monkeypatch
):
    source = await make_source(session)
    monkeypatch.setattr(
        SourceRepository, "set_status", raise_on_processed(RuntimeError("upstream unavailable"))
    )

    with pytest.raises(RuntimeError):
        await ingest_source(ctx_for(session, job_try=3), str(source.id))

    await session.refresh(source)
    assert source.status == SourceStatus.FAILED
    assert source.error_message == "upstream unavailable"

    job = await IngestionJobRepository(session).latest_for_source(source.id)
    assert job is not None
    assert job.status == IngestionJobStatus.DEAD
    assert job.retry_count == 3
    assert job.error_type == "RuntimeError"


async def test_one_attempt_writes_exactly_one_ingestion_job_row(session, monkeypatch):
    source = await make_source(session)
    monkeypatch.setattr(
        SourceRepository, "set_status", raise_on_processed(RuntimeError("upstream unavailable"))
    )

    with pytest.raises(RuntimeError):
        await ingest_source(ctx_for(session, job_try=3), str(source.id))

    jobs = await IngestionJobRepository(session).list_for_source(source.id)
    assert len(jobs) == 1


async def test_a_missing_source_raises_instead_of_hanging(session):
    with pytest.raises(ValueError, match="not found"):
        await ingest_source(ctx_for(session, job_try=1), str(uuid.uuid4()))
