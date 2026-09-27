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
    QuestionSuggesterDep,
    SessionDep,
    SessionTitlerDep,
    SettingsDep,
)
from api.errors import (
    CHAT_ANSWER_NOT_FOUND,
    CHAT_MESSAGE_NOT_FOUND,
    CHAT_SESSION_BUSY,
    CHAT_SESSION_NOT_FOUND,
    CHAT_THREAD_NOT_FOUND,
    ApiError,
    ErrorResponse,
)
from common.pagination import Page
from models.chat import ChatMessage, ChatSession
from repo.chat import ChatDep, HistoryTurn
from services.chat_answers import build_producer
from services.chat_stream import ChatStream

router = APIRouter(tags=["chat"])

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
    """One chunk behind a claim."""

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


class VariantResponse(BaseModel):
    """One attempt at a question, or one edit of it, as the `‹ 2 / 3 ›` switcher needs it."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    variant_index: int


class ChatMessageResponse(BaseModel):
    """One turn as the client re-renders it."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    depth: int
    role: str
    content: str
    model_name: str | None
    stopped: bool
    citations: list[CitationResponse]
    created_at: datetime
    variant_index: int | None = None
    variants: list[VariantResponse] = []
    suggested_questions: list[str] = []


class AskRequest(BaseModel):
    """A question. `session_id` continues a conversation; null starts one."""

    message: str = Field(..., min_length=1, description="The question to answer.")
    session_id: uuid.UUID | None = None
    source_ids: list[uuid.UUID] | None = Field(
        default=None,
        min_length=1,
        description="Answer from these sources only. Omitted or null searches all of them.",
    )


class AskResponse(BaseModel):
    """Where to read the answer from."""

    thread_id: uuid.UUID
    session_id: uuid.UUID


class RetryRequest(BaseModel):
    """Answer this question again. No text: the question is the one already asked."""

    source_ids: list[uuid.UUID] | None = Field(
        default=None,
        min_length=1,
        description="Answer from these sources only. Omitted or null searches all of them.",
    )


class EditRequest(BaseModel):
    """Ask this question again with new text, as a new branch beside the old one."""

    message: str = Field(..., min_length=1, description="The edited question.")
    source_ids: list[uuid.UUID] | None = Field(
        default=None,
        min_length=1,
        description="Answer from these sources only. Omitted or null searches all of them.",
    )


class ActiveQuestionRequest(BaseModel):
    """Which edit of a question the conversation should continue from."""

    message_id: uuid.UUID


class ActiveAnswerRequest(BaseModel):
    """Which attempt the conversation should continue from."""

    answer_id: uuid.UUID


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
    """The whole conversation, oldest first, citations included."""
    await _owned_session(chat_repo, current_user, session_id)
    messages = _flatten(await chat_repo.load_history(session_id))
    return Page[ChatMessageResponse](
        items=messages,
        total=len(messages),
        page=1,
        page_size=max(len(messages), 1),
    )


def _flatten(history: list[HistoryTurn]) -> list[ChatMessageResponse]:
    """The active branch as the flat user/assistant transcript a client draws."""
    rows: list[ChatMessageResponse] = []
    for turn in history:
        edits = [
            VariantResponse(id=edit.id, variant_index=number)
            for number, edit in enumerate(turn.question_variants, start=1)
        ]
        rows.append(
            ChatMessageResponse(
                id=turn.question.id,
                depth=turn.question.depth,
                role="user",
                content=turn.question.content,
                model_name=None,
                stopped=False,
                citations=[],
                created_at=turn.question.created_at,
                variant_index=next(
                    (edit.variant_index for edit in edits if edit.id == turn.question.id), None
                ),
                variants=edits,
            )
        )
        if turn.answer is None:
            continue
        rows.append(
            ChatMessageResponse(
                id=turn.answer.id,
                depth=turn.question.depth,
                role="assistant",
                content=turn.answer.content,
                model_name=turn.answer.model_name,
                stopped=turn.answer.stopped,
                citations=[
                    CitationResponse.model_validate(citation)
                    for citation in turn.answer.citations
                ],
                created_at=turn.answer.created_at,
                variant_index=turn.answer.variant_index,
                variants=[
                    VariantResponse.model_validate(variant) for variant in turn.variants
                ],
                suggested_questions=turn.answer.suggested_questions or [],
            )
        )
    return rows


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
    """Delete a conversation."""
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
    """Which of a notebook's sources its answers lean on, most cited first."""
    ranked = await chat_repo.most_cited_sources(
        notebook.id,
        limit=page_params.page_size,
        offset=(page_params.page - 1) * page_params.page_size,
    )
    return Page[CitedSourceResponse](
        items=[CitedSourceResponse(source_id=sid, times_cited=n) for sid, n in ranked],
        total=await chat_repo.count_cited_sources(notebook.id),
        page=page_params.page,
        page_size=page_params.page_size,
    )


async def _owned_session(
    chat_repo: ChatDep, user: CurrentUser, session_id: uuid.UUID
) -> ChatSession:
    """Load a session the user may see, or 404."""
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
    suggester: QuestionSuggesterDep,
) -> AskResponse:
    """Start an answer and hand back the thread it will be written to."""
    chat_session = await _resolve_session(chat_repo, current_user, notebook, body.session_id)
    _refuse_if_busy(chat_runner, chat_session.id)
    needs_title = chat_session.title is None and not await chat_repo.has_answer(chat_session.id)
    message = await chat_repo.append_question(
        chat_session, body.message, parent_answer_id=chat_session.active_answer_id
    )
    await session.commit()

    return await _start_run(
        chat_stream=chat_stream,
        chat_runner=chat_runner,
        engine=engine,
        session_factory=session_factory,
        settings=settings,
        notebook_id=notebook.id,
        chat_session_id=chat_session.id,
        message_id=message.id,
        question=body.message,
        source_ids=body.source_ids,
        titler=titler if needs_title else None,
        suggester=suggester,
        user_id=current_user.id,
    )


@router.post(
    "/chat/messages/{message_id}/retry",
    response_model=AskResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_409_CONFLICT: {"model": ErrorResponse},
    },
)
async def retry_answer(
    message_id: uuid.UUID,
    body: RetryRequest,
    current_user: CurrentUser,
    chat_repo: ChatDep,
    chat_stream: ChatStreamDep,
    chat_runner: ChatRunnerDep,
    engine: AnswerEngineDep,
    session_factory: ChatSessionFactoryDep,
    settings: SettingsDep,
    suggester: QuestionSuggesterDep,
) -> AskResponse:
    """Answer an existing question again, as a new variant of it."""
    message, chat_session = await _owned_message(chat_repo, current_user, message_id)
    _refuse_if_busy(chat_runner, chat_session.id)
    return await _start_run(
        chat_stream=chat_stream,
        chat_runner=chat_runner,
        engine=engine,
        session_factory=session_factory,
        settings=settings,
        notebook_id=chat_session.notebook_id,
        chat_session_id=chat_session.id,
        message_id=message.id,
        question=message.content,
        source_ids=body.source_ids,
        titler=None,
        suggester=suggester,
        user_id=current_user.id,
    )


@router.post(
    "/chat/messages/{message_id}/edit",
    response_model=AskResponse,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_409_CONFLICT: {"model": ErrorResponse},
    },
)
async def edit_question(
    message_id: uuid.UUID,
    body: EditRequest,
    current_user: CurrentUser,
    chat_repo: ChatDep,
    session: SessionDep,
    chat_stream: ChatStreamDep,
    chat_runner: ChatRunnerDep,
    engine: AnswerEngineDep,
    session_factory: ChatSessionFactoryDep,
    settings: SettingsDep,
    suggester: QuestionSuggesterDep,
) -> AskResponse:
    """Ask a question again with new text, and answer the edit (D41)."""
    message, chat_session = await _owned_message(chat_repo, current_user, message_id)
    _refuse_if_busy(chat_runner, chat_session.id)
    edited = await chat_repo.edit_question(chat_session, message, body.message)
    await session.commit()
    return await _start_run(
        chat_stream=chat_stream,
        chat_runner=chat_runner,
        engine=engine,
        session_factory=session_factory,
        settings=settings,
        notebook_id=chat_session.notebook_id,
        chat_session_id=chat_session.id,
        message_id=edited.id,
        question=body.message,
        source_ids=body.source_ids,
        titler=None,
        suggester=suggester,
        user_id=current_user.id,
    )


@router.patch(
    "/chat/sessions/{session_id}/active-question",
    response_model=ChatSessionResponse,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def set_active_question(
    session_id: uuid.UUID,
    body: ActiveQuestionRequest,
    current_user: CurrentUser,
    chat_repo: ChatDep,
    session: SessionDep,
) -> ChatSessionResponse:
    """Switch the conversation to another edit of a question — the switcher on a user row."""
    chat_session = await _owned_session(chat_repo, current_user, session_id)
    message = await chat_repo.get_message(body.message_id)
    if message is None or message.session_id != chat_session.id:
        raise ApiError(
            status.HTTP_404_NOT_FOUND,
            CHAT_MESSAGE_NOT_FOUND,
            "The requested message could not be found.",
        )
    await chat_repo.set_active_question(chat_session, message)
    await session.commit()
    await session.refresh(chat_session)
    return ChatSessionResponse.model_validate(chat_session)


@router.patch(
    "/chat/sessions/{session_id}/active-answer",
    response_model=ChatSessionResponse,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
    },
)
async def set_active_answer(
    session_id: uuid.UUID,
    body: ActiveAnswerRequest,
    current_user: CurrentUser,
    chat_repo: ChatDep,
    session: SessionDep,
) -> ChatSessionResponse:
    """Switch the conversation to another attempt — the `‹ 2 / 3 ›` control."""
    chat_session = await _owned_session(chat_repo, current_user, session_id)
    answer = await chat_repo.get_answer(body.answer_id)
    owning_question = (
        await chat_repo.get_message(answer.message_id) if answer is not None else None
    )
    if owning_question is None or owning_question.session_id != chat_session.id:
        raise ApiError(
            status.HTTP_404_NOT_FOUND,
            CHAT_ANSWER_NOT_FOUND,
            "The requested answer could not be found.",
        )
    await chat_repo.set_active_answer(chat_session, answer)
    await session.commit()
    await session.refresh(chat_session)
    return ChatSessionResponse.model_validate(chat_session)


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
    """The thread as SSE: `status`, `token`, `citation`, then `done` or `error`."""
    await _authorize_thread(chat_repo, chat_stream, current_user, thread_id)
    return StreamingResponse(
        _events(chat_stream, thread_id, request, last_event_id or "0"),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _events(
    chat_stream: ChatStream, thread_id: uuid.UUID, request: Request, last_id: str
) -> AsyncIterator[str]:
    """Frames for one thread until it ends, the client leaves, or nothing comes."""
    while True:
        if await request.is_disconnected():
            return
        events = await chat_stream.read(thread_id, last_id=last_id, block_ms=BLOCK_MS)
        if not events:
            yield ": keep-alive\n\n"
            continue
        for event in events:
            last_id = event.id
            yield f"id: {event.id}\nevent: {event.event}\ndata: {event.data}\n\n"
            if ChatStream.is_terminal(event.event):
                return


async def _start_run(
    *,
    chat_stream: ChatStream,
    chat_runner: ChatRunnerDep,
    engine: AnswerEngineDep,
    session_factory: ChatSessionFactoryDep,
    settings: SettingsDep,
    notebook_id: uuid.UUID,
    chat_session_id: uuid.UUID,
    message_id: uuid.UUID,
    question: str,
    source_ids: list[uuid.UUID] | None,
    titler: SessionTitlerDep,
    suggester: QuestionSuggesterDep | None = None,
    user_id: uuid.UUID,
) -> AskResponse:
    """Open a thread and start answering `message_id` on it."""
    thread_id = uuid.uuid4()
    await chat_stream.set_meta(
        thread_id, {"session_id": str(chat_session_id), "notebook_id": str(notebook_id)}
    )
    await chat_runner.start(
        thread_id,
        build_producer(
            engine=engine,
            session_factory=session_factory,
            session_id=chat_session_id,
            message_id=message_id,
            question=question,
            notebook_id=notebook_id,
            source_ids=source_ids,
            model_name=settings.llm.model,
            titler=titler,
            suggester=suggester,
            user_id=user_id,
        ),
        session_id=chat_session_id,
        user_id=user_id,
    )
    return AskResponse(thread_id=thread_id, session_id=chat_session_id)


def _refuse_if_busy(chat_runner: ChatRunnerDep, session_id: uuid.UUID) -> None:
    """Refuse a second run on a session that already has one."""
    if chat_runner.session_is_busy(session_id):
        raise ApiError(
            status.HTTP_409_CONFLICT,
            CHAT_SESSION_BUSY,
            "This conversation is already generating an answer.",
        )


async def _owned_message(
    chat_repo: ChatDep, user: CurrentUser, message_id: uuid.UUID
) -> tuple[ChatMessage, ChatSession]:
    """Load a question the user may see, with its session, or 404."""
    message = await chat_repo.get_message(message_id)
    if message is None:
        raise ApiError(
            status.HTTP_404_NOT_FOUND,
            CHAT_MESSAGE_NOT_FOUND,
            "The requested message could not be found.",
        )
    return message, await _owned_session(chat_repo, user, message.session_id)


async def _resolve_session(
    chat_repo: ChatDep, user: CurrentUser, notebook, session_id: uuid.UUID | None
) -> ChatSession:
    """The session to append to: the one asked for, or a new one in this notebook."""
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
    """A thread is readable by whoever may read the session it belongs to."""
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
    """Stop an answer early — the Stop button."""
    await _authorize_thread(chat_repo, chat_stream, current_user, thread_id)
    await chat_runner.request_stop(thread_id, grace=settings.chat.stop_grace_seconds)
