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

IN_FLIGHT_STATUSES = frozenset({SourceStatus.PENDING, SourceStatus.PROCESSING})


class SourceResponse(BaseModel):
    """One source as a client sees it — the row minus what only the server may use."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    notebook_id: uuid.UUID
    content_hash: str
    file_size_bytes: int
    filename: str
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
    """The whole notebook's ingest state in one response — the polling payload."""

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
    """A link to ingest."""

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
    """Accept a file into a notebook owned by the current user."""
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
    """Submit a web page as a source."""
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
    """One page of a notebook's sources, newest first."""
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
    """Every source's ingest state in one cheap response, for polling."""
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
    """Redirect to a short-lived presigned URL for the source's original file."""
    source = await source_repo.get_by_id(visible_sources(current_user), source_id)
    if not source:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code=SOURCE_NOT_FOUND,
            message="Source not found",
        )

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
    """Delete a source, its chunks in Qdrant and its files in object storage."""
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
    """Re-enqueue ingestion for a source that is not currently being ingested."""
    source = await source_repo.get_by_id(visible_sources(current_user), source_id)
    if not source:
        raise ApiError(status.HTTP_404_NOT_FOUND, SOURCE_NOT_FOUND, "Source not found")

    if source.status in IN_FLIGHT_STATUSES:
        raise ApiError(
            status.HTTP_409_CONFLICT,
            SOURCE_IN_PROGRESS,
            f"This source is already being ingested (status '{source.status}').",
        )

    await source_repo.set_status(source, SourceStatus.PENDING, error_message=None)
    await session.commit()
    await queue.enqueue_job(func_name="ingest_source", source_id=str(source.id))
    return SourceUploadResponse(source_id=source.id, status=source.status)
