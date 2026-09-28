# /tests/unit/workers/test_ingestion_worker.py
"""ingest_source never leaves a source stuck in `processing` (job-status-tracking.md §5).

Two things are exercised here, and they are deliberately separate:

- **The taxonomy.** `SourceRepository.set_status` is monkeypatched to raise at the
  PROCESSED call — the last statement of the happy path — which drives every branch
  the worker's except clauses contain without needing a corrupt file to produce each
  error type. Assertions check terminal *status*, per §5: there is no HTTP response
  in this code path to assert against at all.
- **The wiring.** One happy-path test with a real text file in a fake object store,
  proving the worker actually downloads, ingests and records a chunk count rather
  than merely surviving.

Everything below the `rag/` boundary is stubbed. This suite runs on in-memory SQLite
with no Docker, so there is no MinIO to download from and no Qdrant to upsert into.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest
from arq import Retry
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import Settings
from models.ingestion_job import IngestionJobStatus
from models.llm_call import LlmCall
from models.notebook import Notebook
from models.source import Source, SourceStatus, SourceType
from models.user import User
from rag.ingestion.loaders.web_loader import WebLoader
from rag.schemas import Chunk, FetchedPage, LoaderError, WebLoaderMethod
from repo.ingestion_job import IngestionJobRepository
from repo.llm_calls import LlmCallRepository
from repo.sources import SourceRepository
from services.storage import ObjectStorage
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


STORAGE_KEY = "sources/notes.txt"
TEXT_BYTES = b"Body text, long enough to be worth a chunk."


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
        file_size_bytes=len(TEXT_BYTES),
        storage_key=STORAGE_KEY,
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


class FakeStorage:
    """An ObjectStorage double: a dict of keys to bytes, written to real temp files.

    Pre-loaded with the object `make_source`'s row points at, so a test that is about
    an error *later* in the job does not have to set up a download that succeeds.
    """

    def __init__(self, objects: dict[str, bytes] | None = None) -> None:
        self.objects = {STORAGE_KEY: TEXT_BYTES} if objects is None else objects

    async def download(self, key: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self.objects[key])

    async def put(self, key: str, data: bytes, content_type: str | None = None) -> None:
        self.objects[key] = data


class FakeIngestionService:
    """An IngestionService double: records the call, returns the chunks it was given.

    Nothing below the `rag/` boundary is under test here — `tests/unit/rag/` owns the
    loader, the chunker and the service's own ordering. What this asserts is that the
    worker hands over a real local path and a SourceMetadata that matches the row.
    """

    def __init__(self, chunks: list[Chunk] | None = None, error: Exception | None = None):
        self.chunks = chunks or []
        self.error = error
        self.calls: list[tuple] = []

    async def ingest(
        self,
        file_path,
        source_metadata,
        chunk_config,
        notebook_id,
        chunker=None,
        embedding_service=None,
    ):
        self.calls.append((Path(file_path), file_path.read_bytes(), source_metadata, notebook_id))
        # Embeds through what the worker handed in, as the real service does — that
        # call is what the ledger is meant to see.
        if embedding_service is not None and self.chunks:
            await embedding_service.abatch_embed([chunk.text for chunk in self.chunks], 4)
        if self.error is not None:
            raise self.error
        return self.chunks


class FakeEmbeddingService:
    async def abatch_embed(self, texts, dimension):
        return [[0.0] * dimension for _ in texts]


def worker_settings() -> Settings:
    """_env_file=None so a developer's src/.env cannot decide whether tests pass."""
    return Settings(_env_file=None, environment="test", auth={"enabled": False})


def ctx_for(
    session: AsyncSession,
    *,
    job_try: int,
    storage: FakeStorage | None = None,
    ingestion_service: FakeIngestionService | None = None,
) -> dict:
    return {
        "database": FakeDatabase(session),
        "storage": storage or FakeStorage(),
        "ingestion_service": ingestion_service or FakeIngestionService(),
        "embedding_service": FakeEmbeddingService(),
        "settings": worker_settings(),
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


class HangingIngestionService:
    """An ingest that outlives any deadline — a CPU-only embedder on a long page."""

    async def ingest(self, *args, **kwargs):
        await asyncio.sleep(3600)


def ctx_with_job_timeout(session: AsyncSession, *, job_try: int, seconds: int) -> dict:
    ctx = ctx_for(session, job_try=job_try)
    ctx["ingestion_service"] = HangingIngestionService()
    ctx["settings"] = Settings(
        _env_file=None,
        environment="test",
        auth={"enabled": False},
        queue={"job_timeout_seconds": seconds},
    )
    return ctx


async def test_an_ingest_that_outlives_the_job_timeout_is_retried_not_cancelled(session):
    # Before the deadline, arq's own timeout cancelled the task: CancelledError walked
    # past every except clause and left the attempt `running` with no retry coming.
    source = await make_source(session)

    with pytest.raises(Retry):
        await ingest_source(ctx_with_job_timeout(session, job_try=1, seconds=1), str(source.id))

    jobs = await IngestionJobRepository(session).list_for_source(source.id)
    assert [job.status for job in jobs] == [IngestionJobStatus.FAILED]
    assert "did not finish within" in jobs[0].error_message


async def test_an_ingest_that_outlives_the_job_timeout_on_its_last_try_ends_failed(session):
    source = await make_source(session)

    with pytest.raises(TimeoutError):
        await ingest_source(ctx_with_job_timeout(session, job_try=3, seconds=1), str(source.id))

    await session.refresh(source)
    assert source.status is SourceStatus.FAILED
    assert "did not finish within" in source.error_message


async def test_a_source_deleted_before_its_job_ran_is_skipped_without_raising(session):
    source_id = uuid.uuid4()

    await ingest_source(ctx_for(session, job_try=1), str(source_id))

    assert await IngestionJobRepository(session).list_for_source(source_id) == []


async def test_a_successful_ingest_downloads_the_object_and_records_the_chunk_count(session):
    source = await make_source(session)
    chunks = [
        Chunk(
            source_id=source.id,
            source_type="text",
            chunk_index=index,
            text="body",
            section_path=[],
        )
        for index in range(3)
    ]
    service = FakeIngestionService(chunks)

    await ingest_source(ctx_for(session, job_try=1, ingestion_service=service), str(source.id))

    (path, content, metadata, notebook_id) = service.calls[0]
    # The bytes reached a real local file, under the original leaf name — the two
    # things TextLoader needs to tell a Markdown file from a log excerpt.
    assert content == TEXT_BYTES
    assert path.name == "notes.txt"
    assert (metadata.source_id, metadata.source_type) == (source.id, "text")
    assert notebook_id == source.notebook_id

    await session.refresh(source)
    assert source.status == SourceStatus.PROCESSED
    assert source.chunk_count == 3
    assert source.error_message is None

    job = await IngestionJobRepository(session).latest_for_source(source.id)
    assert job is not None
    assert job.status == IngestionJobStatus.COMPLETED
    assert job.completed_at is not None


async def test_a_web_source_is_fetched_archived_and_then_read_back_from_the_archive(
    session, monkeypatch
):
    source = await make_source(session)
    source.source_type = SourceType.WEB
    # A web source's filename IS the submitted URL, and its storage_key is reserved
    # at submit with nothing behind it — the worker does the write (architecture.md §9.1).
    source.filename = "https://example.com/article"
    source.storage_key = ObjectStorage.key_for(source.notebook_id, source.id, "source.html")
    source.file_size_bytes = 0
    await session.flush()

    page = FetchedPage(
        # The FINAL url, after a redirect the submitted one knew nothing about.
        url="https://example.com/article/v2",
        content=b"# Heading\n\nBody of the article.\n",
        content_type="text/markdown",
        method=WebLoaderMethod.JINA,
    )

    async def fake_fetch(self, url: str, method=None) -> FetchedPage:
        assert url == "https://example.com/article"
        return page

    monkeypatch.setattr(WebLoader, "fetch", fake_fetch)

    storage = FakeStorage(objects={})
    service = FakeIngestionService()
    await ingest_source(
        ctx_for(session, job_try=1, storage=storage, ingestion_service=service), str(source.id)
    )

    (path, content, metadata, _) = service.calls[0]
    # `.md`, not the `.html` the API reserved: load() branches on the suffix, and a
    # Markdown archive named .html would be handed to trafilatura as if it were a page.
    assert path.name == "source.md"
    assert content == page.content
    assert metadata.url == "https://example.com/article/v2"
    assert metadata.filename == "https://example.com/article"

    await session.refresh(source)
    assert source.storage_key.endswith("source.md")
    assert storage.objects[source.storage_key] == page.content
    assert source.file_size_bytes == len(page.content)
    assert source.metadata_json["fetch_method"] == "jina"
    assert source.metadata_json["final_url"] == "https://example.com/article/v2"
    # Named after the page, while `filename` keeps the URL the next re-ingest fetches.
    assert source.title == "Heading"
    assert source.filename == "https://example.com/article"
    assert source.status == SourceStatus.PROCESSED


async def test_a_web_source_that_cannot_be_fetched_ends_dead_without_retrying(
    session, monkeypatch
):
    source = await make_source(session)
    source.source_type = SourceType.WEB
    source.filename = "https://example.com/gone"
    await session.flush()

    async def fake_fetch(self, url: str, method=None) -> FetchedPage:
        raise LoaderError("https://example.com/gone returned HTTP 404")

    monkeypatch.setattr(WebLoader, "fetch", fake_fetch)

    # A 404 or a blocked address answers the same way on every attempt: terminal,
    # like a parse failure, rather than three retries spent proving it.
    ctx = ctx_for(session, job_try=1, storage=FakeStorage(objects={}))
    await ingest_source(ctx, str(source.id))

    await session.refresh(source)
    assert source.status == SourceStatus.FAILED
    assert "404" in source.error_message

    job = await IngestionJobRepository(session).latest_for_source(source.id)
    assert job is not None
    assert job.status == IngestionJobStatus.DEAD
    assert job.error_type == "LoaderError"


async def test_the_temp_file_is_gone_once_the_job_returns(session):
    source = await make_source(session)
    service = FakeIngestionService()

    await ingest_source(ctx_for(session, job_try=1, ingestion_service=service), str(source.id))

    # A worker that leaks one temp file per job fills its disk in a week, and the
    # failure lands on an unrelated job hours later.
    (path, _, _, _) = service.calls[0]
    assert not path.exists()


# ── the usage ledger ─────────────────────────────────────────────────────────


def body_chunks(source: Source, count: int = 3) -> list[Chunk]:
    return [
        Chunk(
            source_id=source.id,
            source_type="text",
            chunk_index=index,
            text="body text",
            section_path=[],
        )
        for index in range(count)
    ]


async def ledger_rows(session: AsyncSession) -> list[LlmCall]:
    return list((await session.scalars(select(LlmCall))).all())


async def test_an_ingest_s_embedding_is_one_ledger_row_under_its_job_and_owner(session):
    source = await make_source(session)
    service = FakeIngestionService(body_chunks(source))

    await ingest_source(ctx_for(session, job_try=1, ingestion_service=service), str(source.id))

    [row] = await ledger_rows(session)
    job = await IngestionJobRepository(session).latest_for_source(source.id)
    notebook = await session.get(Notebook, source.notebook_id)
    assert row.operation == "embed_documents"
    assert row.job_id == job.id
    assert row.notebook_id == source.notebook_id
    assert row.user_id == notebook.user_id
    assert row.session_id is None
    assert row.input_tokens > 0
    assert (row.provider, row.model) == (
        worker_settings().embedding.provider,
        worker_settings().embedding.model,
    )


async def test_a_retried_attempt_still_records_what_it_embedded(session):
    source = await make_source(session)
    service = FakeIngestionService(body_chunks(source), error=RuntimeError("qdrant down"))

    with pytest.raises(Retry):
        await ingest_source(
            ctx_for(session, job_try=1, ingestion_service=service), str(source.id)
        )

    [row] = await ledger_rows(session)
    job = await IngestionJobRepository(session).latest_for_source(source.id)
    assert job.status == IngestionJobStatus.FAILED
    assert row.job_id == job.id


async def test_an_ingest_that_embedded_nothing_writes_no_ledger_row(session):
    source = await make_source(session)

    await ingest_source(ctx_for(session, job_try=1), str(source.id))

    assert await ledger_rows(session) == []


async def test_a_ledger_that_cannot_be_written_does_not_fail_the_job(session, monkeypatch):
    source = await make_source(session)
    service = FakeIngestionService(body_chunks(source))

    async def broken(*args, **kwargs):
        raise RuntimeError("ledger is down")

    monkeypatch.setattr(LlmCallRepository, "add_many", broken)

    await ingest_source(ctx_for(session, job_try=1, ingestion_service=service), str(source.id))

    await session.refresh(source)
    assert source.status == SourceStatus.PROCESSED


class FakeRedis:
    def __init__(self) -> None:
        self.jobs: list[tuple[str, dict]] = []

    async def enqueue_job(self, func_name: str, **kwargs: object) -> None:
        self.jobs.append((func_name, kwargs))


async def test_a_processed_source_asks_for_its_notebooks_starters_to_be_refreshed(session):
    source = await make_source(session)
    redis = FakeRedis()
    ctx = ctx_for(session, job_try=1) | {"redis": redis}

    await ingest_source(ctx, str(source.id))

    [(name, kwargs)] = redis.jobs
    assert name == "refresh_starter_questions"
    assert kwargs["notebook_id"] == str(source.notebook_id)
    # Deferred, so a burst of uploads regenerates once rather than per file.
    assert kwargs["_defer_by"] == worker_settings().suggestions.starter_debounce_seconds


async def test_a_failed_ingest_does_not_refresh_starters(session):
    source = await make_source(session)
    redis = FakeRedis()
    ctx = ctx_for(
        session, job_try=1, ingestion_service=FakeIngestionService(error=LoaderError("bad"))
    ) | {"redis": redis}

    await ingest_source(ctx, str(source.id))

    assert redis.jobs == []
