# /src/workers/ingestion_worker.py
"""The one place `rag/` meets infrastructure (CLAUDE.md, §3.1).

Everything Postgres, object storage and ARQ is here; everything parse-, chunk- and
embed-shaped is behind `IngestionService.ingest()`. The split is what lets
`scripts/ingest_cli.py` and `eval/` run the identical engine with none of this.

The three source types differ in exactly one thing — how a local file comes to
exist. A PDF and a text file are already in object storage and get downloaded; a web
source has nothing behind its `storage_key` yet and gets fetched, archived, and then
read back from the archive (D24, architecture.md §9.1). From `ingest()` onward the
three are byte-for-byte the same code path, which is why `_materialize` returns a
path and metadata rather than each branch running its own pipeline.

Each attempt's embedding calls are metered into a sink of its own and written to the
`llm_calls` ledger under the attempt's `ingestion_jobs` row, whatever the outcome — a
failed attempt still spent what it embedded.
"""

import asyncio
import tempfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

import structlog
from arq import Retry
from openinference.semconv.trace import SpanAttributes

from common.tracing import current_span, operation_span
from config import Settings
from models.ingestion_job import IngestionJob, IngestionJobStatus
from models.notebook import Notebook
from models.source import Source, SourceStatus, SourceType
from rag.ingestion.loaders.web_loader import WebLoader
from rag.schemas import (
    ChunkConfig,
    ChunkerError,
    LoaderError,
    SourceMetadata,
    WebFetchConfig,
    WebLoaderMethod,
)
from repo.ingestion_job import IngestionJobRepository
from repo.llm_calls import LlmCallRepository
from repo.sources import SourceRepository
from services.llm.embeddings import MeteredEmbeddingService
from services.llm.schemas import LLMUsage
from services.llm.usage import ListUsageSink
from services.storage import ObjectStorage
from services.suggestions import (
    processed_source_ids,
    request_starter_refresh,
    starter_fingerprint,
)

log = structlog.get_logger(__name__)

# How long before arq's own timeout the job gives up by itself; see _deadline_seconds.
_DEADLINE_MARGIN_SECONDS = 15


async def ingest_source(ctx, source_id: str) -> None:
    """Take one source from `pending` to `processed`, or to a readable failure.

    Never leaves a source in `processing` (job-status-tracking.md §5): every path
    out of the try block below writes a terminal state for the source, or leaves it
    `processing` only because a retry of this same job is already scheduled.
    """
    # arq runs each job in its own task, and a task gets a *copy* of the context, so
    # what is bound below cannot escape into the next job. clear_contextvars() first
    # anyway: it costs nothing, and it is what keeps this correct if the job is ever
    # awaited inline — from a test, or from a future in-process caller — rather than
    # scheduled as its own task.
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(
        job_id=ctx.get("job_id"),
        job_try=ctx.get("job_try", 1),
        source_id=source_id,
    )
    started = time.perf_counter()

    # Fetch the source from the repository
    database = ctx.get("database")
    storage = ctx.get("storage")
    ingestion_service = ctx.get("ingestion_service")
    embedding_service = ctx.get("embedding_service")
    settings: Settings | None = ctx.get("settings")

    if any(
        component is None
        for component in [database, storage, ingestion_service, embedding_service, settings]
    ):
        log.error("ingest.context_incomplete")
        raise ValueError("One or more required components are not available in the context.")
    # One span per attempt, so the embedding calls this job makes arrive as one
    # trace rather than as hundreds of loose spans with nothing saying which source
    # they belong to. A no-op when tracing is off; see common/tracing.py.
    async with operation_span(
        "ingest.source",
        **{"workbooklm.source_id": source_id, "workbooklm.job_try": str(ctx.get("job_try", 1))},
    ), database.session() as db_session:
        source_repo = SourceRepository(db_session)
        ingestion_job_repo = IngestionJobRepository(db_session)
        source = await source_repo.get_source_by_id(uuid.UUID(source_id))

        if not source:
            # Every enqueue happens after its row is committed, so a missing row means
            # the source was deleted (itself, or with its notebook) while the job sat
            # in Redis — or the database was reset under a live queue. There is nothing
            # to ingest and no row to mark `failed`, and a retry cannot make the row
            # reappear, so the job ends as a no-op rather than an arq failure with a
            # traceback that reads like a bug.
            log.warning("ingest.source_missing")
            return

        structlog.contextvars.bind_contextvars(notebook_id=str(source.notebook_id))
        log.info("ingest.started", source_type=source.source_type.value)
        # The file or URL is what an ingest trace is looked up by, so it goes in the
        # span's input — the column Phoenix lists traces by.
        root_span = current_span()
        root_span.set(
            **{
                SpanAttributes.INPUT_VALUE: source.filename,
                "workbooklm.notebook_id": str(source.notebook_id),
            }
        )

        job_try = ctx.get("job_try", 1)
        # One row per attempt (D26), created here and updated in place as this
        # attempt resolves — never a second row for the same attempt.
        ingestion_job = await ingestion_job_repo.create(
            IngestionJob(
                source_id=source.id,
                status=IngestionJobStatus.RUNNING,
                retry_count=job_try,
                max_retries=settings.queue.max_tries,
                started_at=datetime.now(UTC),
            )
        )
        await source_repo.set_status(source, status=SourceStatus.PROCESSING)
        await db_session.commit()

        # The notebook's owner is who the ledger bills: an account's usage report
        # reads rows by `user_id` (`api.auth.visible_llm_calls`), and an ingest has no
        # request user to take it from. Read now, while the session is known good.
        notebook = await db_session.get(Notebook, source.notebook_id)
        owner_id = notebook.user_id if notebook is not None else None
        usage = ListUsageSink()
        metered_embedder = MeteredEmbeddingService(
            embedding_service,
            operation="embed_documents",
            provider=settings.embedding.provider,
            model_name=settings.embedding.model,
            sink=usage,
            notebook_id=source.notebook_id,
        )

        deadline = _deadline_seconds(settings)
        try:
            # A directory, not a NamedTemporaryFile: the leaf name carries the
            # original extension, which is what TextLoader reads to tell a Markdown
            # file from a log excerpt and what WebLoader reads to tell an HTML
            # archive from a Markdown one. It is removed on every path out.
            with tempfile.TemporaryDirectory(prefix="workbooklm-ingest-") as tmpdir:
                budget = asyncio.timeout(deadline)
                try:
                    async with budget:
                        file_path, metadata = await _materialize(
                            source,
                            directory=Path(tmpdir),
                            storage=storage,
                            source_repo=source_repo,
                            settings=settings,
                        )
                        # The fetch above is the one write a web source makes before
                        # parsing; commit it separately so a parse failure still
                        # leaves the archive reachable for debugging rather than
                        # rolling it back into a row that points at an object nobody
                        # can find.
                        await db_session.commit()

                        chunks = await ingestion_service.ingest(
                            file_path,
                            metadata,
                            _chunk_config(settings),
                            notebook_id=source.notebook_id,
                            embedding_service=metered_embedder,
                        )
                except TimeoutError as e:
                    # str(TimeoutError()) is "", and that is what error_message would
                    # show the user; say what actually ran out. Only for our own
                    # deadline — a socket timeout inside keeps its own message.
                    if not budget.expired():
                        raise
                    raise TimeoutError(
                        f"Ingestion did not finish within {deadline:.0f}s "
                        "(queue.job_timeout_seconds)."
                    ) from e

            await source_repo.record_chunks(source, chunk_count=len(chunks))
            await source_repo.set_status(source, status=SourceStatus.PROCESSED)
            await ingestion_job_repo.finish(ingestion_job, status=IngestionJobStatus.COMPLETED)
            await db_session.commit()
            root_span.set(**{SpanAttributes.OUTPUT_VALUE: f"{len(chunks)} chunks"})
            log.info(
                "ingest.completed",
                chunk_count=len(chunks),
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
            # The notebook's set of sources just changed, so its starter questions
            # may be stale. Deferred, so a burst of uploads regenerates once.
            await _request_starters(ctx, db_session, source.notebook_id, settings)
        except (LoaderError, ChunkerError) as e:
            # A parse failure that will fail identically on every retry — terminal
            # regardless of job_try, unlike the generic branch below (§4).
            log.error("ingest.failed", exc_info=True)
            await db_session.rollback()
            await source_repo.set_status(source, status=SourceStatus.FAILED, error_message=str(e))
            await ingestion_job_repo.finish(
                ingestion_job,
                status=IngestionJobStatus.DEAD,
                error_message=str(e),
                error_type=type(e).__name__,
            )
            await db_session.commit()

        except Exception as e:
            max_tries = settings.queue.max_tries
            # A failed statement leaves the session unusable until it is rolled back;
            # without this, every write below would raise PendingRollbackError and the
            # source would be left in `processing` — the one outcome §5 forbids.
            await db_session.rollback()
            if job_try >= max_tries:
                await source_repo.set_status(
                    source, status=SourceStatus.FAILED, error_message=str(e)
                )
                await ingestion_job_repo.finish(
                    ingestion_job,
                    status=IngestionJobStatus.DEAD,
                    error_message=str(e),
                    error_type=type(e).__name__,
                )
                await db_session.commit()
                log.error(
                    "ingest.failed",
                    max_tries=max_tries,
                    duration_ms=round((time.perf_counter() - started) * 1000, 2),
                    exc_info=True,
                )
                raise e
            await ingestion_job_repo.finish(
                ingestion_job,
                status=IngestionJobStatus.FAILED,
                error_message=str(e),
                error_type=type(e).__name__,
            )
            await db_session.commit()
            log.warning(
                "ingest.retry_scheduled",
                max_tries=max_tries,
                defer_seconds=settings.queue.retry_delay_seconds * job_try,
                exc_info=True,
            )
            raise Retry(defer=settings.queue.retry_delay_seconds * job_try) from e
        finally:
            # In `finally`, after whichever branch ran has committed the job's state:
            # a retried or dead attempt was billed for what it embedded before it
            # failed, and leaving it out would make failures look free.
            await _record_usage(
                database, usage.records, job_id=ingestion_job.id, user_id=owner_id
            )


async def _materialize(
    source: Source,
    *,
    directory: Path,
    storage: ObjectStorage,
    source_repo: SourceRepository,
    settings: Settings,
) -> tuple[Path, SourceMetadata]:
    """Put the source's bytes on local disk and describe them to the loader.

    The only place the three source types differ. Everything downstream — chunk,
    validate, embed, upsert, status — is one code path.

    Raises:
        LoaderError: a web page could not be fetched. Terminal, like a parse failure:
            a 404 or a blocked address answers the same way on every attempt.
    """
    match source.source_type:
        case SourceType.PDF | SourceType.TEXT:
            # The stored object's key ends in the user's own filename, but the key is
            # not trusted as a path: `Path(...).name` is what keeps a filename
            # carrying `../` from writing outside the temp directory.
            file_path = directory / (Path(source.filename).name or "source")
            await storage.download(source.storage_key, file_path)
            return file_path, SourceMetadata(
                source_id=source.id,
                source_type=source.source_type.value,
                filename=source.filename,
            )

        case SourceType.WEB:
            # `filename` holds the normalized URL for a web source (D22-D24) — there
            # is no file, and no Content-Type, at submission time.
            url = source.filename
            fetch_config = _fetch_config(settings)
            page = await WebLoader(fetch_config).fetch(url)
            # In a thread: trafilatura parses the whole page to find the title, and
            # a large one would otherwise stall every other job on this event loop.
            title = await asyncio.to_thread(WebLoader.title_of, page)

            # The leaf name comes from what the fetch produced, not from the `.html`
            # the API reserved: `load()` branches on the suffix, and a Markdown
            # archive named `.html` would be handed to trafilatura as if it were a
            # page. FetchedPage.suffix owns that decision so the two cannot disagree.
            storage_key = ObjectStorage.key_for(
                source.notebook_id, source.id, f"source{page.suffix}"
            )
            await storage.put(storage_key, page.content, content_type=page.content_type)
            await source_repo.record_archive(
                source,
                storage_key=storage_key,
                file_size_bytes=len(page.content),
                # Without `fetch_method`, "why does this source have no headings" is
                # unanswerable six weeks later (architecture.md §5.1). `final_url` is
                # recorded because a redirect means the page read is not the page
                # submitted, and `filename` still holds what the user typed.
                metadata={
                    "fetch_method": page.method.value,
                    "final_url": page.url,
                    "content_type": page.content_type,
                    "fetched_at": datetime.now(UTC).isoformat(),
                    # What the UI names the source by (Source.title); the URL is
                    # only a fallback for a page that declares no title.
                    "title": title,
                },
            )

            file_path = directory / f"source{page.suffix}"
            file_path.write_bytes(page.content)
            return file_path, SourceMetadata(
                source_id=source.id,
                source_type=source.source_type.value,
                filename=url,
                # The URL actually READ, after redirects: it becomes every web chunk's
                # `url`, and a citation pointing at the submitted URL would send a
                # reader somewhere the quoted text does not appear.
                url=page.url,
            )

        case unsupported:
            # Unreachable while SourceType stays closed, and deliberately not a
            # LoaderError: a source type with no branch here is a bug in this file,
            # not content that failed to parse.
            raise ValueError(f"Unsupported source type: {unsupported}")


async def _request_starters(ctx, db_session, notebook_id: uuid.UUID, settings: Settings) -> None:
    """Ask for the notebook's starter questions to be regenerated. Never raises: the
    source is processed and committed, and chips must not undo that."""
    redis = ctx.get("redis")
    if redis is None or settings.suggestions.starter_count == 0:
        return
    try:
        fingerprint = starter_fingerprint(await processed_source_ids(db_session, notebook_id))
    except Exception as exc:  # noqa: BLE001 - see above
        log.warning("starters.fingerprint_failed", error_type=type(exc).__name__)
        return
    await request_starter_refresh(
        redis.enqueue_job,
        notebook_id,
        fingerprint,
        defer_seconds=settings.suggestions.starter_debounce_seconds,
    )


async def _record_usage(
    database,
    records: list[LLMUsage],
    *,
    job_id: uuid.UUID,
    user_id: uuid.UUID | None,
) -> None:
    """Batch-insert one attempt's usage into `llm_calls`. Never raises (§8.3).

    Its own session and transaction, for the reason `services.chat_answers` gives
    for its twin: the job's outcome is already committed, and a lost ledger batch
    must not turn a processed source into a failed job or swallow a `Retry`.
    """
    if not records:
        return
    try:
        async with database.session() as session:
            await LlmCallRepository(session).add_many(records, user_id=user_id, job_id=job_id)
            await session.commit()
    except Exception as exc:  # noqa: BLE001 - a lost ledger batch must not fail the job
        log.warning(
            "llm_calls.write_failed", error_type=type(exc).__name__, calls=len(records)
        )


def _deadline_seconds(settings: Settings) -> float:
    """The job's own budget: a little under arq's `timeout`, so this one fires first.

    arq enforces its timeout by *cancelling* the task, and CancelledError is not an
    Exception — it walks past every except clause in `ingest_source`, the attempt is
    never recorded, arq does not retry it, and the source sits in `processing` for
    good (job-status-tracking.md §5). Hitting our own deadline first turns the same
    event into a TimeoutError, which the generic branch retries and, on the last
    try, marks `failed`. The margin is what those final writes have to run in.
    """
    timeout = settings.queue.job_timeout_seconds
    return timeout - min(_DEADLINE_MARGIN_SECONDS, timeout * 0.1)


def _chunk_config(settings: Settings) -> ChunkConfig:
    """`IngestionSettings` → the engine's own config object.

    The mapping lives here rather than in `rag/`: constraint 2 is that `config.py` is
    the single reader of the environment, and `ChunkConfig`'s docstring is the other
    half of that contract — the engine is handed values, it never looks them up.
    """
    return ChunkConfig(
        chunk_size=settings.ingestion.chunk_size,
        chunk_overlap=settings.ingestion.chunk_overlap,
        min_chunk_size=settings.ingestion.min_chunk_size,
        tokenizer=settings.ingestion.tokenizer,
    )


def _fetch_config(settings: Settings) -> WebFetchConfig:
    """`IngestionSettings` → `WebFetchConfig`, for the same reason as `_chunk_config`."""
    return WebFetchConfig(
        method=WebLoaderMethod(settings.ingestion.fetch_method),
        timeout_seconds=settings.ingestion.fetch_timeout_seconds,
        max_size_mb=settings.ingestion.max_fetch_size_mb,
        max_redirects=settings.ingestion.max_fetch_redirects,
        jina_api_key=settings.ingestion.jina_api_key,
    )
