# /src/api/routes/chat.py

import uuid
from datetime import datetime

from fastapi import APIRouter, status
from pydantic import BaseModel, ConfigDict, Field

from api.auth import CurrentUser, OwnedNotebook, visible_chat_sessions
from api.dependencies import PageParamsDep, SessionDep
from api.errors import CHAT_SESSION_NOT_FOUND, ApiError, ErrorResponse
from common.pagination import Page
from models.chat import ChatRole, ChatSession
from repo.chat import ChatDep

router = APIRouter(tags=["chat"])


class ChatSessionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    notebook_id: uuid.UUID
    title: str | None
    created_at: datetime
    updated_at: datetime


class ChatSessionCreateRequest(BaseModel):
    title: str | None = Field(
        None,
        max_length=255,
        description="Optional title; normally written from the first question.",
    )


class ChatSessionUpdateRequest(BaseModel):
    """PATCH: an absent key is untouched, an explicit null clears the title."""

    title: str | None = Field(None, max_length=255)


class CitationChunkResponse(BaseModel):
    """One chunk behind a claim. `source_id` is null when the source was deleted —
    the citation outlives the document, and the UI shows the claim without a link."""

    model_config = ConfigDict(from_attributes=True)

    chunk_id: uuid.UUID
    source_id: uuid.UUID | None


class CitationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    ordinal: int
    claim: str
    confidence: float
    verified: bool
    chunks: list[CitationChunkResponse]


class ChatMessageResponse(BaseModel):
    """One turn as the client re-renders it.

    Citations are nested rather than returned as a separate collection: the client
    draws them inside the message bubble, and a second request to assemble one
    screen is a refresh that flickers.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    position: int
    role: ChatRole
    content: str
    model_name: str | None
    citations: list[CitationResponse]
    created_at: datetime


class CitedSourceResponse(BaseModel):
    source_id: uuid.UUID
    times_cited: int


@router.post(
    "/notebooks/{notebook_id}/chat/sessions",
    response_model=ChatSessionResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def create_chat_session(
    notebook: OwnedNotebook,
    body: ChatSessionCreateRequest,
    chat_repo: ChatDep,
    session: SessionDep,
) -> ChatSessionResponse:
    """Open a conversation inside a notebook owned by the current user."""
    chat_session = await chat_repo.create_session(notebook.id, title=body.title)
    await session.commit()
    return ChatSessionResponse.model_validate(chat_session)


@router.get(
    "/notebooks/{notebook_id}/chat/sessions",
    response_model=Page[ChatSessionResponse],
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def list_chat_sessions(
    notebook: OwnedNotebook,
    page_params: PageParamsDep,
    chat_repo: ChatDep,
) -> Page[ChatSessionResponse]:
    """One page of a notebook's conversations, newest first."""
    scope = chat_repo.in_notebook(notebook.id)
    sessions = await chat_repo.list_page(
        scope,
        limit=page_params.page_size,
        offset=(page_params.page - 1) * page_params.page_size,
    )
    return Page[ChatSessionResponse](
        items=[ChatSessionResponse.model_validate(item) for item in sessions],
        total=await chat_repo.count(scope),
        page=page_params.page,
        page_size=page_params.page_size,
    )


@router.get(
    "/chat/sessions/{session_id}/messages",
    response_model=Page[ChatMessageResponse],
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def list_chat_messages(
    session_id: uuid.UUID,
    current_user: CurrentUser,
    chat_repo: ChatDep,
) -> Page[ChatMessageResponse]:
    """The whole conversation, oldest first, citations included.

    Unpaged in substance — a transcript read at page 3 is a transcript nobody can
    follow — but wrapped in `Page` so the client parses one collection shape here as
    everywhere else. Ordering is `position`, the conversation's own sequence, because
    `created_at` is identical for turns written in one transaction.
    """
    await _owned_session(chat_repo, current_user, session_id)
    messages = await chat_repo.load_history(session_id)
    return Page[ChatMessageResponse](
        items=[ChatMessageResponse.model_validate(message) for message in messages],
        total=len(messages),
        page=1,
        page_size=max(len(messages), 1),
    )


@router.patch(
    "/chat/sessions/{session_id}",
    response_model=ChatSessionResponse,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def rename_chat_session(
    session_id: uuid.UUID,
    body: ChatSessionUpdateRequest,
    current_user: CurrentUser,
    chat_repo: ChatDep,
    session: SessionDep,
) -> ChatSessionResponse:
    """Rename a conversation — normally what the client does after the first answer."""
    chat_session = await _owned_session(chat_repo, current_user, session_id)
    await chat_repo.rename_session(chat_session, body.model_dump(exclude_unset=True))
    await session.commit()
    await session.refresh(chat_session)
    return ChatSessionResponse.model_validate(chat_session)


@router.delete(
    "/chat/sessions/{session_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def delete_chat_session(
    session_id: uuid.UUID,
    current_user: CurrentUser,
    chat_repo: ChatDep,
    session: SessionDep,
) -> None:
    """Delete a conversation. Messages, citations and their chunks cascade in Postgres.

    Nothing to do in Qdrant or MinIO: a transcript owns no chunks and no bytes, it
    only points at a source's.
    """
    chat_session = await _owned_session(chat_repo, current_user, session_id)
    await chat_repo.delete_session(chat_session)
    await session.commit()


@router.get(
    "/notebooks/{notebook_id}/chat/cited-sources",
    response_model=Page[CitedSourceResponse],
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def most_cited_sources(
    notebook: OwnedNotebook,
    page_params: PageParamsDep,
    chat_repo: ChatDep,
) -> Page[CitedSourceResponse]:
    """Which of a notebook's sources its answers lean on, most cited first.

    One GROUP BY over an indexed column — the query `citations_json` could not have
    served without reading and parsing every message ever written (D34).
    """
    ranked = await chat_repo.most_cited_sources(notebook.id, limit=page_params.page_size)
    return Page[CitedSourceResponse](
        items=[CitedSourceResponse(source_id=sid, times_cited=n) for sid, n in ranked],
        total=len(ranked),
        page=1,
        page_size=page_params.page_size,
    )


async def _owned_session(
    chat_repo: ChatDep, user: CurrentUser, session_id: uuid.UUID
) -> ChatSession:
    """Load a session the user may see, or 404.

    404 rather than 403 for someone else's session, as everywhere else: a 403 would
    confirm the id exists to a caller who has no business knowing.
    """
    chat_session = await chat_repo.get_session(visible_chat_sessions(user), session_id)
    if chat_session is None:
        raise ApiError(
            status.HTTP_404_NOT_FOUND,
            CHAT_SESSION_NOT_FOUND,
            "The requested chat session could not be found.",
        )
    return chat_session
