# /src/api/routes/notebooks.py

import uuid
from datetime import datetime

from fastapi import APIRouter, status
from pydantic import BaseModel, ConfigDict, Field

from api.auth import CurrentUser, OwnedNotebook
from api.dependencies import PageParamsDep
from api.errors import ErrorResponse
from common.pagination import Page
from repo.notebooks import NotebookDep

router = APIRouter(tags=["notebooks"])


class NotebookResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    description: str | None

    created_at: datetime
    updated_at: datetime


class NotebookCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255, description="The name of the notebook.")
    description: str | None = Field(None, description="An optional description of the notebook.")


class NotebookUpdateRequest(BaseModel):
    name: str | None = Field(
        None, min_length=1, max_length=255, description="The new name of the notebook.")
    description: str | None = Field(None, description="The new description of the notebook.")


class NotebookDetailResponse(NotebookResponse):
    # Placeholder for future fields, e.g., list of sources, chat sessions, etc.
    pass


@router.post(
    "/notebooks",
    response_model=NotebookResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse}
    })
async def create_notebook(
    current_user: CurrentUser, 
    notebook_data: NotebookCreateRequest, 
    notebook_repo: NotebookDep
) -> NotebookResponse:
    """Create a new notebook for the current user."""
    new_notebook = await notebook_repo.create_notebook(
        user_id=current_user.id,
        name=notebook_data.name,
        description=notebook_data.description
    )
    return NotebookResponse.model_validate(new_notebook)


@router.get(
    "/notebooks", 
    response_model=Page[NotebookResponse],
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse}, 
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse}
    })
async def list_notebooks(
    current_user: CurrentUser, 
    page_params: PageParamsDep, 
    notebook_repo: NotebookDep
) -> Page[NotebookResponse]:
    """List all notebooks owned by the current user."""
    limit = page_params.page_size
    offset = (page_params.page - 1) * page_params.page_size

    notebooks = await notebook_repo.get_notebooks_by_user(
        current_user.id, 
        limit=limit, 
        offset=offset
    )
    total = await notebook_repo.count(current_user.id)
    return Page[NotebookResponse](
        items=[NotebookResponse.model_validate(nb) for nb in notebooks],
        total=total,
        page=page_params.page,
        page_size=page_params.page_size
    )


@router.get(
    "/notebooks/{notebook_id}",
    response_model=NotebookDetailResponse,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}
    })
async def get_notebook(
    notebook: OwnedNotebook, 
    notebook_repo: NotebookDep
) -> NotebookDetailResponse:
    """Retrieve details of a specific notebook owned by the current user."""
    notebook_detail = await notebook_repo.get_notebook_by_id(notebook.id)
    return NotebookDetailResponse.model_validate(notebook_detail)


@router.patch(
    "/notebooks/{notebook_id}",
    response_model=NotebookDetailResponse,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}
    })
async def update_notebook(
    notebook_data: NotebookUpdateRequest, 
    notebook: OwnedNotebook, 
    notebook_repo: NotebookDep
) -> NotebookDetailResponse:
    """Update a specific notebook owned by the current user."""
    updated_notebook = await notebook_repo.update_notebook(
        notebook.id,
        name=notebook_data.name,
        description=notebook_data.description
    )
    return NotebookDetailResponse.model_validate(updated_notebook)


@router.delete(
    "/notebooks/{notebook_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}
    })
async def delete_notebook(
    notebook: OwnedNotebook, 
    notebook_repo: NotebookDep
):
    """Delete a specific notebook owned by the current user."""
    await notebook_repo.delete_notebook(notebook.id)
