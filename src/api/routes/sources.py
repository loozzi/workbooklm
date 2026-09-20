# /src/api/routes/sources.py

import hashlib
import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from fastapi import APIRouter, UploadFile, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict

from api.auth import CurrentUser, OwnedNotebook, visible_sources
from api.dependencies import (
    PageParamsDep,
    QueueDep,
    SessionDep,
    SettingsDep,
    StorageDep,
    VectorStoreDep,
)
from api.errors import (
    SOURCE_DUPLICATE,
    SOURCE_IN_PROGRESS,
    SOURCE_LIMIT_REACHED,
    SOURCE_NOT_FOUND,
    SOURCE_TOO_LARGE,
    SOURCE_UNSUPPORTED_TYPE,
    SOURCE_UPLOAD_FAILED,
    ApiError,
    ErrorResponse,
)
from common.pagination import Page
from models.source import SourceStatus, source_type_for_filename
from repo.sources import SourceDep
from services.storage import ObjectStorage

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
    source_repo: SourceDep,
    session: SessionDep,
    settings: SettingsDep,
    storage: StorageDep,
    queue: QueueDep,
) -> SourceUploadResponse:
    """Validate and store an upload to a notebook owned by the current user.

    This endpoint is a placeholder for Phase 3, when uploads will be validated and
    processed before being committed to the notebook. For now, it simply returns the
    notebook details.
    """
    file_size = None
    if file.size is None:
        file_size = len(await file.read())
        await file.seek(0)  # Reset the file pointer after reading
    else:
        file_size = int(file.size)

    if file_size > settings.ingestion.max_file_size_bytes:
        raise ApiError(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            code=SOURCE_TOO_LARGE,
            message=(
                "Uploaded file exceeds the maximum allowed size of "
                f"{settings.ingestion.max_file_size_mb} MB."
            ),
        )

    # From the filename, not from file.content_type: the header is client-supplied
    # and unverifiable. One lookup answers both "is this supported?" and "which
    # loader reads it?", so the two can never disagree.
    source_type = source_type_for_filename(file.filename)
    if source_type is None or source_type.value not in settings.ingestion.allowed_source_types:
        raise ApiError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code=SOURCE_UNSUPPORTED_TYPE,
            message=f"Uploaded file '{file.filename}' is not a supported format.",
        )

    content_hash = hashlib.sha256(await file.read()).hexdigest()
    await file.seek(0)
    is_duplicated = await source_repo.is_duplicated(notebook.id, content_hash)
    if is_duplicated:
        raise ApiError(
            status_code=status.HTTP_409_CONFLICT,
            code=SOURCE_DUPLICATE,
            message="A source with the same content already exists in this notebook.",
        )

    limit_reached = await source_repo.count_for_notebook(notebook.id) \
                            >= settings.ingestion.max_sources_per_notebook
    if limit_reached:
        raise ApiError(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            code=SOURCE_LIMIT_REACHED,
            message="The notebook has reached its source limit.",
        )

    try:
        source_id = uuid.uuid4()
        storage_key = ObjectStorage.key_for(notebook.id, source_id, file.filename)
        await storage.put(storage_key, await file.read(), content_type=file.content_type)

        source = await source_repo.create_pending(
            source_id=source_id,
            notebook_id=notebook.id,
            filename=file.filename,
            source_type=source_type,
            content_hash=content_hash,
            file_size_bytes=int(file_size),
            storage_key=storage_key,
        )

        await session.commit()
    except Exception as e:
        await storage.delete(storage_key)

        raise ApiError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            code=SOURCE_UPLOAD_FAILED,
            message="Failed to upload the source file.",
            details={"error": str(e)},
        ) from e

    await queue.enqueue_job(func_name="ingest_source", source_id=str(source.id))
    
    return SourceUploadResponse(
        source_id=source.id,
        status=source.status,
    )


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
    },
)
async def download_source(
    source_id: uuid.UUID,
    current_user: CurrentUser,
    source_repo: SourceDep,
    storage: StorageDep,
):
    """Redirect to a short-lived presigned URL for the source's original file.

    The API never buffers the bytes: boto3 signs the URL locally (no network call),
    and the client's browser talks to S3/MinIO directly for the transfer itself.
    """
    source = await source_repo.get_by_id(visible_sources(current_user), source_id)
    if not source:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code=SOURCE_NOT_FOUND,
            message="Source not found",
        )

    url = await storage.presigned_url(source.storage_key)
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
