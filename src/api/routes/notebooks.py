# /src/api/routes/notebooks.py

import hashlib
import uuid
from datetime import datetime

from fastapi import APIRouter, UploadFile, status
from pydantic import BaseModel, ConfigDict, Field

from api.auth import CurrentUser, OwnedNotebook, record_admin_action, visible_notebooks
from api.dependencies import PageParamsDep, SessionDep, SettingsDep, StorageDep
from api.errors import (
    SOURCE_DUPLICATE,
    SOURCE_LIMIT_REACHED,
    SOURCE_TOO_LARGE,
    SOURCE_UNSUPPORTED_TYPE,
    SOURCE_UPLOAD_FAILED,
    ApiError,
    ErrorResponse,
)
from common.pagination import Page
from models.admin_action import AdminActionTarget, AdminActionType
from models.source import SourceStatus, source_type_for_filename
from repo.notebooks import NotebookDep
from repo.sources import SourceDep
from services.storage import ObjectStorage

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
    """Every field optional — this is a PATCH, and an absent field means "leave it".

    Read with `exclude_unset=True`, never by testing for None: `description: null` is
    a request to clear the description, and a handler that cannot tell it apart from
    an absent key either refuses to clear or clears on every partial update.
    """

    name: str | None = Field(
        None, min_length=1, max_length=255, description="The new name of the notebook.")
    description: str | None = Field(None, description="The new description of the notebook.")


class NotebookDetailResponse(NotebookResponse):
    # Placeholder for future fields, e.g., list of sources, chat sessions, etc.
    pass


class NotebookSourceUploadResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    source_id: uuid.UUID
    status: SourceStatus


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
    response_model=Page[NotebookResponse],
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse}
    })
async def list_notebooks(
    current_user: CurrentUser,
    page_params: PageParamsDep,
    notebook_repo: NotebookDep,
) -> Page[NotebookResponse]:
    """List the notebooks the current user may see."""
    # The scope comes from auth.py, not from a filter written here: this handler must
    # not become a second place that decides what "mine" means.
    scope = visible_notebooks(current_user)

    notebooks = await notebook_repo.list_page(
        scope,
        limit=page_params.page_size,
        offset=(page_params.page - 1) * page_params.page_size,
    )
    total = await notebook_repo.count(scope)
    return Page[NotebookResponse](
        items=[NotebookResponse.model_validate(nb) for nb in notebooks],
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
    """Retrieve details of a specific notebook owned by the current user.

    No query here: resolving `OwnedNotebook` loaded the row already, and asking for it
    again would be a second round trip for an object we are already holding.
    """
    return NotebookDetailResponse.model_validate(notebook)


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
    # exclude_unset is what makes this a PATCH: only the keys the client actually sent
    # reach the row, so `{"description": null}` clears it while `{"name": "x"}` leaves
    # it alone.
    changes = notebook_data.model_dump(exclude_unset=True)
    updated_notebook = await notebook_repo.update(notebook, changes)
    await session.commit()
    # updated_at is onupdate=func.now(), a SQL-side expression, so after an UPDATE the
    # ORM knows its value is stale and expires the attribute; reading it from the
    # synchronous serializer would then attempt IO outside a greenlet. Refresh *after*
    # the commit — refreshing before discards the pending changes and commits nothing.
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
) -> None:
    """Delete a specific notebook owned by the current user.

    Phase 3: the notebook's sources cascade in Postgres, but its Qdrant collection
    (`notebook_{id}`) and its object-storage prefix (`{notebook_id}/`) do not — both
    have to be dropped here once those stores hold anything.
    """
    # Called unconditionally and with no role check of our own: record_admin_action
    # writes nothing when target_owner_id is the actor's own id, so an ordinary owner
    # deleting their own notebook produces no row. Keeping the "is this mine?"
    # question inside auth.py is the whole point of routing it through that helper.
    await record_admin_action(
        session,
        settings,
        admin=current_user,
        action=AdminActionType.DELETE_NOTEBOOK,
        target_type=AdminActionTarget.NOTEBOOK,
        target_id=notebook.id,
        target_owner_id=notebook.user_id,
        detail={"notebook_name": notebook.name},
    )
    await notebook_repo.delete(notebook)
    # One commit for both writes. Committing inside the repository would let the
    # notebook disappear while the audit row explaining it did not, and an audit log
    # that can disagree with the data is not a control.
    await session.commit()


@router.post(
    "/notebooks/{notebook_id}/sources",
    response_model=NotebookSourceUploadResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_409_CONFLICT: {"model": ErrorResponse},
        status.HTTP_411_LENGTH_REQUIRED: {"model": ErrorResponse},
        status.HTTP_413_CONTENT_TOO_LARGE: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse}
    }
)
async def validated_upload(
    file: UploadFile,
    notebook: OwnedNotebook,
    source_repo: SourceDep,
    session: SessionDep,
    settings: SettingsDep,
    storage: StorageDep,
) -> NotebookDetailResponse:
    """Validate an upload to a specific notebook owned by the current user.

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

    # TODO: In Phase 3, enqueue the source for processing here, and return a 202 Accepted

    return NotebookSourceUploadResponse(
        source_id=source.id,
        status=source.status
    )