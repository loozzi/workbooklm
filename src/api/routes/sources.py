# /src/api/routes/sources.py

import uuid
from datetime import datetime

from fastapi import APIRouter, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict

from api.auth import CurrentUser, visible_sources
from api.dependencies import SessionDep, StorageDep
from api.errors import SOURCE_NOT_FOUND, ApiError, ErrorResponse
from repo.sources import SourceDep

router = APIRouter(tags=["sources"])


class SourceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    notebook_id: uuid.UUID
    content_hash: str
    file_size_bytes: int
    filename: str
    source_type: str
    status: str


    created_at: datetime
    updated_at: datetime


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
):
    """Delete a source by its ID."""
    source = await source_repo.get_by_id(visible_sources(current_user), source_id)
    if not source:
        raise ApiError(
            status_code=status.HTTP_404_NOT_FOUND,
            code=SOURCE_NOT_FOUND,
            message="Source not found",
        )

    await source_repo.delete(source, session)
    await session.commit()
