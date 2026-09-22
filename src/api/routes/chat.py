# /src/api/routes/chat.py

import uuid
from collections.abc import AsyncIterator
from datetime import datetime

from fastapi import APIRouter, Header, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from api.auth import CurrentUser, OwnedNotebook, visible_chat_sessions
from api.dependencies import (
    AnswerEngineDep,
    ChatRunnerDep,
    ChatSessionFactoryDep,
    ChatStreamDep,
    PageParamsDep,
    SessionDep,
    SessionTitlerDep,
    SettingsDep,
)
from api.errors import (
    CHAT_SESSION_NOT_FOUND,
    CHAT_THREAD_NOT_FOUND,
    ApiError,
    ErrorResponse,
)
from common.pagination import Page
from models.chat import ChatRole, ChatSession
from repo.chat import ChatDep
from services.chat_answers import build_producer
from services.chat_stream import ChatStream

router = APIRouter(tags=["chat"])

# How long a reader parks on Redis before emitting a keep-alive. Long enough that
# an idle thread costs almost nothing, short enough that a client that has gone
# away is noticed and its generator closed.
BLOCK_MS = 15_000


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
    stopped: bool
    citations: list[CitationResponse]
    created_at: datetime


class AskRequest(BaseModel):
    """A question. `session_id` continues a conversation; null starts one."""

    message: str = Field(..., min_length=1, description="The question to answer.")
    session_id: uuid.UUID | None = None
    # Not checked against the notebook's sources here: retrieval filters on
    # `notebook_id` inside Qdrant as well (D29), so another notebook's id matches
    # nothing rather than leaking. `[]` is refused rather than answered — it would
    # retrieve nothing and still pay for an answer saying so.
    source_ids: list[uuid.UUID] | None = Field(
        default=None,
        min_length=1,
        description="Answer from these sources only. Omitted or null searches all of them.",
    )


class AskResponse(BaseModel):
    """Where to read the answer from.

    202, not 200 with a stream: the answer is not in this response and is not tied to
    it (D35). The client opens the thread next, and may open it again after a drop.
    """

    thread_id: uuid.UUID
    session_id: uuid.UUID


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
    ranked = await chat_repo.most_cited_sources(
        notebook.id,
        limit=page_params.page_size,
        offset=(page_params.page - 1) * page_params.page_size,
    )
    return Page[CitedSourceResponse](
        items=[CitedSourceResponse(source_id=sid, times_cited=n) for sid, n in ranked],
        # Every cited source, not len(ranked): a page-sized total made `has_next`
        # false on page 1 and pinned `page` to 1 whatever the client asked for.
        total=await chat_repo.count_cited_sources(notebook.id),
        page=page_params.page,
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


@router.post(
    "/notebooks/{notebook_id}/chat",
    response_model=AskResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def ask(
    notebook: OwnedNotebook,
    body: AskRequest,
    current_user: CurrentUser,
    chat_repo: ChatDep,
    session: SessionDep,
    chat_stream: ChatStreamDep,
    chat_runner: ChatRunnerDep,
    engine: AnswerEngineDep,
    session_factory: ChatSessionFactoryDep,
    settings: SettingsDep,
    titler: SessionTitlerDep,
) -> AskResponse:
    """Start an answer and hand back the thread it will be written to.

    The question is committed before the run starts, so a client that refreshes
    immediately sees what it asked rather than an empty session. The run then belongs
    to the process, not to this request — see `ChatRunner` for what owns it and
    `GET /chat/threads/{id}/events` for how it is read.
    """
    chat_session = await _resolve_session(chat_repo, current_user, notebook, body.session_id)
    # Titled once, from the first question that gets answered (D37) — "no answer
    # yet" rather than "title is None": a user who cleared the title with PATCH asked
    # for an untitled session, and the next question must not undo that. Nor
    # `position == 1`: the title is written with the answer, so a first question
    # whose run failed would have left the session untitled for good.
    needs_title = chat_session.title is None and not await chat_repo.has_answer(chat_session.id)
    await chat_repo.append_user_message(chat_session, body.message)
    await session.commit()

    thread_id = uuid.uuid4()
    await chat_stream.set_meta(
        thread_id, {"session_id": str(chat_session.id), "notebook_id": str(notebook.id)}
    )
    await chat_runner.start(
        thread_id,
        build_producer(
            engine=engine,
            session_factory=session_factory,
            session_id=chat_session.id,
            question=body.message,
            notebook_id=notebook.id,
            source_ids=body.source_ids,
            model_name=settings.llm.model,
            titler=titler if needs_title else None,
            user_id=current_user.id,
        ),
        session_id=chat_session.id,
        user_id=current_user.id,
    )
    return AskResponse(thread_id=thread_id, session_id=chat_session.id)


@router.get(
    "/chat/threads/{thread_id}/events",
    responses={
        status.HTTP_200_OK: {"content": {"text/event-stream": {}}},
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def thread_events(
    thread_id: uuid.UUID,
    request: Request,
    current_user: CurrentUser,
    chat_repo: ChatDep,
    chat_stream: ChatStreamDep,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    """The thread as SSE: `status`, `token`, `citation`, then `done` or `error`.

    Replays from the beginning by default and from `Last-Event-ID` when the browser
    sends one back — EventSource does that automatically on reconnect, which is the
    entire recovery path. Re-rendering a few tokens is harmless; losing them is not.

    Disconnecting from this endpoint cancels nothing. The generator below stops when
    the client goes away, and the run carries on writing to Redis (D35).
    """
    await _authorize_thread(chat_repo, chat_stream, current_user, thread_id)
    return StreamingResponse(
        _events(chat_stream, thread_id, request, last_event_id or "0"),
        media_type="text/event-stream",
        # No proxy buffering, or an SSE stream arrives in one lump at the end.
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _events(
    chat_stream: ChatStream, thread_id: uuid.UUID, request: Request, last_id: str
) -> AsyncIterator[str]:
    """Frames for one thread until it ends, the client leaves, or nothing comes.

    `id:` on every frame is what makes resume possible — it is the value the browser
    hands back as `Last-Event-ID`.
    """
    while True:
        if await request.is_disconnected():
            return
        events = await chat_stream.read(thread_id, last_id=last_id, block_ms=BLOCK_MS)
        if not events:
            # A comment frame: it keeps the connection and any proxy in between
            # alive without being delivered to the EventSource as an event.
            yield ": keep-alive\n\n"
            continue
        for event in events:
            last_id = event.id
            yield f"id: {event.id}\nevent: {event.event}\ndata: {event.data}\n\n"
            if ChatStream.is_terminal(event.event):
                return


async def _resolve_session(
    chat_repo: ChatDep, user: CurrentUser, notebook, session_id: uuid.UUID | None
) -> ChatSession:
    """The session to append to: the one asked for, or a new one in this notebook.

    A session the user owns but that belongs to *another* notebook is the same 404 as
    one that does not exist. Accepting it would retrieve from this notebook's sources
    while writing the turn into the other notebook's history — two corpora in one
    transcript, and a condenser rewriting questions against the wrong conversation.
    """
    if session_id is None:
        return await chat_repo.create_session(notebook.id)
    chat_session = await _owned_session(chat_repo, user, session_id)
    if chat_session.notebook_id != notebook.id:
        raise ApiError(
            status.HTTP_404_NOT_FOUND,
            CHAT_SESSION_NOT_FOUND,
            "The requested chat session could not be found.",
        )
    return chat_session


async def _authorize_thread(
    chat_repo: ChatDep, chat_stream: ChatStream, user: CurrentUser, thread_id: uuid.UUID
) -> None:
    """A thread is readable by whoever may read the session it belongs to.

    An expired thread and a thread that never existed are the same 404: Redis has
    forgotten both, and the answer, if there was one, is in the session's history.
    """
    meta = await chat_stream.get_meta(thread_id)
    if not meta:
        raise ApiError(
            status.HTTP_404_NOT_FOUND,
            CHAT_THREAD_NOT_FOUND,
            "The requested chat thread could not be found.",
        )
    await _owned_session(chat_repo, user, uuid.UUID(meta["session_id"]))


@router.delete(
    "/chat/threads/{thread_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def stop_thread(
    thread_id: uuid.UUID,
    current_user: CurrentUser,
    chat_repo: ChatDep,
    chat_stream: ChatStreamDep,
    chat_runner: ChatRunnerDep,
    settings: SettingsDep,
) -> None:
    """Stop an answer early — the Stop button.

    The run winds up rather than being killed: what was already generated is saved
    and the thread ends with `done` carrying `stopped: true`, so a client that
    reloads sees the half it read instead of an empty turn. A run that ignores the
    signal is cancelled after a grace period, because Stop has to stop.

    204 whether or not anything was running: by the time the button is clicked the
    answer may already have landed, and that is not an error to report.
    """
    await _authorize_thread(chat_repo, chat_stream, current_user, thread_id)
    await chat_runner.request_stop(thread_id, grace=settings.chat.stop_grace_seconds)
