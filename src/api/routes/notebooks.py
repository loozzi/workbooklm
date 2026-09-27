# /src/api/routes/notebooks.py

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, status
from pydantic import BaseModel, ConfigDict, Field

from api.auth import (
    CurrentUser,
    OwnedNotebook,
    record_notebook_deletion,
    visible_notebooks,
)
from api.dependencies import (
    PageParamsDep,
    QueueDep,
    SessionDep,
    SettingsDep,
    StorageDep,
    VectorStoreDep,
)
from api.errors import ErrorResponse
from common.pagination import Page
from repo.notebooks import NotebookDep
from services.storage import ObjectStorage
from services.suggestions import (
    processed_source_ids,
    request_starter_refresh,
    starter_fingerprint,
)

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
    """Every field optional — this is a PATCH, and an absent field means "leave it"."""

    name: str | None = Field(
        None, min_length=1, max_length=255, description="The new name of the notebook.")
    description: str | None = Field(None, description="The new description of the notebook.")


class NotebookListItem(NotebookResponse):
    last_active_at: datetime


class StarterQuestionsResponse(BaseModel):
    """What an empty chat offers."""

    questions: list[str]
    status: Literal["ready", "pending", "off"]


class NotebookDetailResponse(NotebookResponse):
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
    notebook_repo: NotebookDep,
    session: SessionDep,
) -> NotebookResponse:
    """Create a new notebook for the current user."""
    new_notebook = await notebook_repo.create(
        user_id=current_user.id,
        name=notebook_data.name,
        description=notebook_data.description,
    )
    await session.commit()
    return NotebookResponse.model_validate(new_notebook)


@router.get(
    "/notebooks",
    response_model=Page[NotebookListItem],
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse}
    })
async def list_notebooks(
    current_user: CurrentUser,
    page_params: PageParamsDep,
    notebook_repo: NotebookDep,
) -> Page[NotebookListItem]:
    """List the notebooks the current user may see, most recently chatted in first."""
    scope = visible_notebooks(current_user)

    notebooks = await notebook_repo.list_page(
        scope,
        limit=page_params.page_size,
        offset=(page_params.page - 1) * page_params.page_size,
    )
    total = await notebook_repo.count(scope)
    return Page[NotebookListItem](
        items=[
            NotebookListItem.model_validate(
                {**NotebookResponse.model_validate(nb).model_dump(), "last_active_at": active}
            )
            for nb, active in notebooks
        ],
        total=total,
        page=page_params.page,
        page_size=page_params.page_size,
    )


@router.get(
    "/notebooks/{notebook_id}",
    response_model=NotebookDetailResponse,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}
    })
async def get_notebook(notebook: OwnedNotebook) -> NotebookDetailResponse:
    """Retrieve details of a specific notebook owned by the current user."""
    return NotebookDetailResponse.model_validate(notebook)


@router.get(
    "/notebooks/{notebook_id}/starter-questions",
    response_model=StarterQuestionsResponse,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}
    })
async def get_starter_questions(
    notebook: OwnedNotebook,
    session: SessionDep,
    queue: QueueDep,
    settings: SettingsDep,
) -> StarterQuestionsResponse:
    """The notebook's starter questions, and a refresh when they are stale."""
    if settings.suggestions.starter_count == 0:
        return StarterQuestionsResponse(questions=[], status="off")
    source_ids = await processed_source_ids(session, notebook.id)
    fingerprint = starter_fingerprint(source_ids)
    stored = list(notebook.starter_questions or [])
    if not source_ids or notebook.starter_fingerprint == fingerprint:
        return StarterQuestionsResponse(questions=stored if source_ids else [], status="ready")
    await request_starter_refresh(queue.enqueue_job, notebook.id, fingerprint)
    return StarterQuestionsResponse(questions=stored, status="pending")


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
    notebook_repo: NotebookDep,
    session: SessionDep,
) -> NotebookDetailResponse:
    """Update a specific notebook owned by the current user."""
    changes = notebook_data.model_dump(exclude_unset=True)
    updated_notebook = await notebook_repo.update(notebook, changes)
    await session.commit()
    await session.refresh(updated_notebook)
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
    current_user: CurrentUser,
    notebook_repo: NotebookDep,
    session: SessionDep,
    settings: SettingsDep,
    vector_store: VectorStoreDep,
    storage: StorageDep,
) -> None:
    """Delete a notebook and everything it owns, in all three stores."""
    await record_notebook_deletion(session, settings, admin=current_user, notebook=notebook)
    await vector_store.delete_notebook(notebook.id)
    await storage.delete_prefix(ObjectStorage.prefix_for(notebook.id))

    await notebook_repo.delete(notebook)
    await session.commit()
