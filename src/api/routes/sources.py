# /src/api/routes/sources.py

import uuid
from collections.abc import Sequence
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

from fastapi import APIRouter, UploadFile, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict

from api.auth import CurrentUser, OwnedNotebook, visible_sources
from api.dependencies import (
    PageParamsDep,
    QueueDep,
    SessionDep,
    StorageDep,
    VectorStoreDep,
)
from api.errors import (
    SOURCE_IN_PROGRESS,
    SOURCE_NOT_FOUND,
    SOURCE_UNAVAILABLE,
    ApiError,
    ErrorResponse,
)
from common.pagination import Page
from models.source import SourceStatus, SourceType
from repo.sources import SourceDep
from services.sources import SourceIntakeDep
from services.storage import ObjectStorage
from services.suggestions import (
    processed_source_ids,
    request_starter_refresh,
    starter_fingerprint,
)

# What a source is shown as when opened in the viewer rather than downloaded. By the
# stored object's suffix, not by `source_type`: a web source is archived as `.html` or
# as `.md` depending on how it was fetched (D25), and the two render differently.
# Anything unlisted is plain text — the uploadable formats are PDF, TXT and Markdown,
# and a text type is the one that can never make the browser run something.
_INLINE_TYPES = {
    ".pdf": "application/pdf",
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
    ".markdown": "text/markdown; charset=utf-8",
}


def _inline_type(storage_key: str) -> str:
    return _INLINE_TYPES.get(PurePosixPath(storage_key).suffix.lower(), "text/plain; charset=utf-8")


router = APIRouter(tags=["sources"])

# The two non-terminal states. Named once because the re-ingest guard and any
# future one (a second upload of the same content, say) have to agree on which
# states mean "a worker is holding this row".
IN_FLIGHT_STATUSES = frozenset({SourceStatus.PENDING, SourceStatus.PROCESSING})


class SourceResponse(BaseModel):
    """One source as a client sees it — the row minus what only the server may use.

    `storage_key` is deliberately absent: the bytes are reached through
    /sources/{id}/download, which signs a short-lived URL, and publishing the key
    would invite clients to build their own.

    `error_message` and `chunk_count` are part of the *status*, not extras. A UI that
    receives "failed" with no reason can only say "failed", and "processed" with no
    chunk count cannot tell a finished source from one that yielded nothing.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    notebook_id: uuid.UUID
    content_hash: str
    file_size_bytes: int
    filename: str
    # The page's own title for a web source once the worker has fetched it; null
    # before that and for uploads. `filename` stays the URL either way.
    title: str | None = None
    source_type: str
    status: SourceStatus
    error_message: str | None
    chunk_count: int

    created_at: datetime
    updated_at: datetime


class SourceStatusItem(BaseModel):
    """One source, reduced to what a progress view redraws."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: SourceStatus
    chunk_count: int
    error_message: str | None
    updated_at: datetime


class NotebookIngestStatus(BaseModel):
    """The whole notebook's ingest state in one response — the polling payload.

    `counts` names every status even at zero, so a client can render counters from
    the keys instead of defending against missing ones, and `in_progress` is derived
    here rather than by each client repeating the same `pending or processing` test.
    That flag is the contract: poll while it is true, stop when it is false.
    """

    notebook_id: uuid.UUID
    sources: list[SourceStatusItem]
    counts: dict[SourceStatus, int]
    in_progress: bool

    @classmethod
    def from_rows(cls, notebook_id: uuid.UUID, rows: Sequence[Any]) -> "NotebookIngestStatus":
        items = [SourceStatusItem.model_validate(row) for row in rows]
        counts = {status: 0 for status in SourceStatus}
        for item in items:
            counts[item.status] += 1
        return cls(
            notebook_id=notebook_id,
            sources=items,
            counts=counts,
            in_progress=any(
                item.status in (SourceStatus.PENDING, SourceStatus.PROCESSING)
                for item in items
            ),
        )


class AddUrlRequest(BaseModel):
    """A link to ingest. No `source_type`: this path only ever makes `web` sources, and
    a field could only contradict it (D22). A plain `str` rather than `HttpUrl` so
    every rejection is one `SOURCE_INVALID_URL` from the service, with its reason,
    instead of FastAPI's validation shape for some and ours for the rest."""

    url: str


class SourceUploadResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    source_id: uuid.UUID
    status: SourceStatus


@router.post(
    "/notebooks/{notebook_id}/sources",
    response_model=SourceUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_409_CONFLICT: {"model": ErrorResponse},
        status.HTTP_411_LENGTH_REQUIRED: {"model": ErrorResponse},
        status.HTTP_413_CONTENT_TOO_LARGE: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
    },
)
async def upload_source(
    file: UploadFile,
    notebook: OwnedNotebook,
    intake: SourceIntakeDep,
) -> SourceUploadResponse:
    """Accept a file into a notebook owned by the current user.

    Every rule — size, format, dedupe, the per-notebook limit — and every write lives
    in SourceIntakeService, because the add-url path enforces the same ones and a
    second copy would drift. What is left here is the HTTP shape: who may post, and
    what a 202 body looks like.
    """
    source = await intake.accept_upload(notebook.id, file)
    return SourceUploadResponse(source_id=source.id, status=source.status)


@router.post(
    "/notebooks/{notebook_id}/add-url",
    response_model=SourceUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_409_CONFLICT: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
    },
)
async def add_url(
    body: AddUrlRequest,
    notebook: OwnedNotebook,
    intake: SourceIntakeDep,
) -> SourceUploadResponse:
    """Submit a web page as a source. JSON, on its own path (D22).

    Returns as soon as the row is written and the job enqueued — the page is fetched
    by the worker, so an unreachable site shows up as `status = failed` on the source,
    not as an error here.
    """
    source = await intake.accept_url(notebook.id, body.url)
    return SourceUploadResponse(source_id=source.id, status=source.status)


@router.get(
    "/notebooks/{notebook_id}/sources",
    response_model=Page[SourceResponse],
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def list_sources(
    notebook: OwnedNotebook,
    page_params: PageParamsDep,
    source_repo: SourceDep,
) -> Page[SourceResponse]:
    """One page of a notebook's sources, newest first.

    Paged through the repository like every other collection rather than loading the
    notebook whole: `page_size` has to be the size *requested* — reporting len(items)
    makes it 0 for an empty notebook, which is a page nobody can step past.
    """
    scope = source_repo.in_notebook(notebook.id)
    sources = await source_repo.list_page(
        scope,
        limit=page_params.page_size,
        offset=(page_params.page - 1) * page_params.page_size,
    )
    return Page[SourceResponse](
        items=[SourceResponse.model_validate(source) for source in sources],
        total=await source_repo.count(scope),
        page=page_params.page,
        page_size=page_params.page_size,
    )


@router.get(
    "/notebooks/{notebook_id}/sources/status",
    response_model=NotebookIngestStatus,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def notebook_ingest_status(
    notebook: OwnedNotebook,
    source_repo: SourceDep,
) -> NotebookIngestStatus:
    """Every source's ingest state in one cheap response, for polling.

    Separate from GET /sources because the two have opposite shapes: the list is
    paged and wide and is fetched when the user opens a notebook, this is unpaged and
    narrow and is fetched on a timer until `in_progress` goes false. Folding them
    together would make the timer pull `metadata_json` for every source once a second.
    """
    rows = await source_repo.status_rows(notebook.id)
    return NotebookIngestStatus.from_rows(notebook.id, rows)


@router.get(
    "/sources/{source_id}",
    response_model=SourceResponse,
    responses={
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def get_source(
    source_id: uuid.UUID,
    current_user: CurrentUser,
    source_repo: SourceDep,
):
    """Get a source by its ID."""
    source = await source_repo.get_by_id(visible_sources(current_user), source_id)
    if not source:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code=SOURCE_NOT_FOUND,
            message="Source not found",
        )

    return SourceResponse.model_validate(source)


@router.get(
    "/sources/{source_id}/download",
    responses={
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_409_CONFLICT: {"model": ErrorResponse},
    },
)
async def download_source(
    source_id: uuid.UUID,
    current_user: CurrentUser,
    source_repo: SourceDep,
    storage: StorageDep,
    inline: bool = False,
):
    """Redirect to a short-lived presigned URL for the source's original file.

    The API never buffers the bytes: boto3 signs the URL locally (no network call),
    and the client's browser talks to S3/MinIO directly for the transfer itself.

    `?inline=true` is the viewer's variant: the same object, signed to be displayed
    rather than saved, with a content type chosen here from the stored suffix (see
    `_INLINE_TYPES`). Still no bytes through the API — a PDF of any size previews
    exactly as it downloads.
    """
    source = await source_repo.get_by_id(visible_sources(current_user), source_id)
    if not source:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code=SOURCE_NOT_FOUND,
            message="Source not found",
        )

    # A web source's key is reserved at submit and filled by the worker's fetch; until
    # then signing it would redirect the browser to the store's own 404 page.
    if source.source_type == SourceType.WEB and source.file_size_bytes == 0:
        raise ApiError(
            status.HTTP_409_CONFLICT,
            SOURCE_UNAVAILABLE,
            "This web page has not been fetched yet.",
        )

    url = await storage.presigned_url(
        source.storage_key, inline_as=_inline_type(source.storage_key) if inline else None
    )
    return RedirectResponse(url)


@router.delete(
    "/sources/{source_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def delete_source(
    source_id: uuid.UUID,
    current_user: CurrentUser,
    source_repo: SourceDep,
    session: SessionDep,
    vector_store: VectorStoreDep,
    storage: StorageDep,
    queue: QueueDep,
):
    """Delete a source, its chunks in Qdrant and its files in object storage.

    External stores first, row last, for the same reason the notebook delete does it
    (see routes/notebooks.py): the row is the only thing that names this source's
    points and its object prefix, so committing it away first would strand both.

    The collection is left alone — it belongs to the notebook, and other sources are
    still in it. `delete_source` filters on notebook + source through the same
    `_scope_filter` every search uses, so the delete reaches exactly this source's
    points, and `prefix_for(notebook, source)` is the object-storage equivalent. The
    prefix, not `storage_key`: a re-ingested or web source can have written more than
    the one file the row names.
    """
    source = await source_repo.get_by_id(visible_sources(current_user), source_id)
    if not source:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code=SOURCE_NOT_FOUND,
            message="Source not found",
        )

    await vector_store.delete_source(source.notebook_id, source.id)
    await storage.delete_prefix(ObjectStorage.prefix_for(source.notebook_id, source.id))

    await source_repo.delete(source, session)
    await session.commit()
    # Starters drawn from this source may ask about it; regenerate from the rest.
    notebook_id = source.notebook_id
    await request_starter_refresh(
        queue.enqueue_job,
        notebook_id,
        starter_fingerprint(await processed_source_ids(session, notebook_id)),
    )


@router.post(
    "/sources/{source_id}/reingest",
    response_model=SourceUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_409_CONFLICT: {"model": ErrorResponse},
    },
)
async def reingest_source(
    source_id: uuid.UUID,
    current_user: CurrentUser,
    source_repo: SourceDep,
    session: SessionDep,
    queue: QueueDep,
) -> SourceUploadResponse:
    """Re-enqueue ingestion for a source that is not currently being ingested.

    Both terminal states qualify. `failed` is the retry a user clicks; `processed` is
    the D32 case — re-running a source under a different chunker or `chunk_size` is a
    supported operation, and the trim after the upsert is what keeps the previous
    run's tail out of Qdrant. `pending` and `processing` are refused with 409: the
    job is already in flight and a second one would race its writes.

    The status moves back to `pending`, mirroring the state a fresh upload starts in,
    so the worker's own pending -> processing transition needs no special case here.
    """
    source = await source_repo.get_by_id(visible_sources(current_user), source_id)
    if not source:
        raise ApiError(status.HTTP_404_NOT_FOUND, SOURCE_NOT_FOUND, "Source not found")

    if source.status in IN_FLIGHT_STATUSES:
        raise ApiError(
            status.HTTP_409_CONFLICT,
            SOURCE_IN_PROGRESS,
            f"This source is already being ingested (status '{source.status}').",
        )

    # error_message cleared with the status: a stale reason beside a running spinner
    # is worse than no reason at all.
    await source_repo.set_status(source, SourceStatus.PENDING, error_message=None)
    await session.commit()
    await queue.enqueue_job(func_name="ingest_source", source_id=str(source.id))
    return SourceUploadResponse(source_id=source.id, status=source.status)
