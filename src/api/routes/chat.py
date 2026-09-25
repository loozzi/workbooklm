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


class VariantResponse(BaseModel):
    """One attempt at a question, or one edit of it, as the `‹ 2 / 3 ›` switcher needs it.

    On an assistant row `id` is an answer's; on a user row it is a question's — the
    one `PATCH …/active-question` takes (D41).

    Id and number only. The text is not here on purpose: switching variant also
    switches branch, so the client re-fetches the transcript anyway, and carrying
    every attempt's full text in every history response would grow the payload with
    every retry anyone ever made.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    variant_index: int


class ChatMessageResponse(BaseModel):
    """One turn as the client re-renders it.

    Still flat, and still carrying `role`, although the storage underneath is a tree
    of questions and answers (D40): a client reading a transcript has no use for the
    tree, and the two rows of a turn are what it draws. `id` is the *answer's* id for
    an assistant turn, which is what `answered`/`done` name and what a retry needs.

    Citations are nested rather than returned as a separate collection: the client
    draws them inside the message bubble, and a second request to assemble one
    screen is a refresh that flickers.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    depth: int
    role: str
    content: str
    model_name: str | None
    stopped: bool
    citations: list[CitationResponse]
    created_at: datetime
    # Which attempt this is and what else there is to switch to — answers on an
    # assistant row, edits of the question on a user row (D41).
    variant_index: int | None = None
    variants: list[VariantResponse] = []
    # Assistant rows only: the follow-up chips generated after this answer. Empty for
    # a question, and for an answer that got none.
    suggested_questions: list[str] = []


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
    """The whole conversation, oldest first, citations included.

    Unpaged in substance — a transcript read at page 3 is a transcript nobody can
    follow — but wrapped in `Page` so the client parses one collection shape here as
    everywhere else. Ordering is `position`, the conversation's own sequence, because
    `created_at` is identical for turns written in one transaction.
    """
    await _owned_session(chat_repo, current_user, session_id)
    messages = _flatten(await chat_repo.load_history(session_id))
    return Page[ChatMessageResponse](
        items=messages,
        total=len(messages),
        page=1,
        page_size=max(len(messages), 1),
    )


def _flatten(history: list[HistoryTurn]) -> list[ChatMessageResponse]:
    """The active branch as the flat user/assistant transcript a client draws.

    The tree is a storage shape, not a wire shape. A turn whose answer has not been
    written yet contributes its question alone — that is the state a client sees when
    it reloads while an answer is still streaming.
    """
    rows: list[ChatMessageResponse] = []
    for turn in history:
        # Numbered by position rather than stored: an edit is a sibling question, and
        # siblings are only ever added, so the order they were asked in is stable.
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
    suggester: QuestionSuggesterDep,
) -> AskResponse:
    """Start an answer and hand back the thread it will be written to.

    The question is committed before the run starts, so a client that refreshes
    immediately sees what it asked rather than an empty session. The run then belongs
    to the process, not to this request — see `ChatRunner` for what owns it and
    `GET /chat/threads/{id}/events` for how it is read.
    """
    chat_session = await _resolve_session(chat_repo, current_user, notebook, body.session_id)
    _refuse_if_busy(chat_runner, chat_session.id)
    # Titled once, from the first question that gets answered (D37) — "no answer
    # yet" rather than "title is None": a user who cleared the title with PATCH asked
    # for an untitled session, and the next question must not undo that. Nor
    # "the question at the root": the title is written with the answer, so a first
    # question whose run failed would have left the session untitled for good.
    needs_title = chat_session.title is None and not await chat_repo.has_answer(chat_session.id)
    # Hung off whatever is active, which is what makes asking on a branch the user
    # switched back to continue *that* branch rather than the newest one.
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
    """Answer an existing question again, as a new variant of it.

    The whole pipeline runs again, retrieval included: a retry after adding a source
    has to be able to reach the new document, and re-running generation over the
    chunks the first attempt happened to find would answer from a corpus the user has
    already changed.

    No titler is passed. A session that has a question to retry has an answer, so
    D37's "titled once" is already spent — and a retry must not be the thing that
    renames a conversation under the user.
    """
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
    """Ask a question again with new text, and answer the edit (D41).

    The edit is a new question beside the old one, not a rewrite of it: the old
    question keeps its answers and follow-ups, reachable through the question's
    `‹ 1 / 2 ›` switcher. Its history stops at the edited question's parent, which is
    what `branch_to(parent_answer_id)` in the producer already gives any question.

    No titler, as for a retry: editing the first question does not rename the
    session. D37 titles a session once, and an edit is not what spends that.
    """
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
    """Switch the conversation to another edit of a question — the switcher on a user row.

    A route of its own rather than a second field on `active-answer`: the two take ids
    of different tables, and one body that accepted either would have to guess which.
    """
    chat_session = await _owned_session(chat_repo, current_user, session_id)
    message = await chat_repo.get_message(body.message_id)
    # Another session's question is the same 404 as one that does not exist.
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
    """Switch the conversation to another attempt — the `‹ 2 / 3 ›` control.

    Nothing is written but the pointer, and nothing is lost: the branch being left
    keeps its turns, and switching back descends to where it was. The client
    re-fetches the transcript afterwards, because changing variant also changes
    everything that follows it.
    """
    chat_session = await _owned_session(chat_repo, current_user, session_id)
    answer = await chat_repo.get_answer(body.answer_id)
    owning_question = (
        await chat_repo.get_message(answer.message_id) if answer is not None else None
    )
    # An answer in someone else's session, or in another session of this user's, is
    # the same 404 as one that does not exist — the id is not this session's to name.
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
    """Open a thread and start answering `message_id` on it.

    Shared by asking and retrying because past this point the two are the same
    operation: a question that exists, and a run that will write one more answer to
    it. The only thing asking does that retrying does not is create the question.

    The run belongs to the process, not to this request — see `ChatRunner` for what
    owns it and `GET /chat/threads/{id}/events` for how it is read.
    """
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
    """Refuse a second run on a session that already has one.

    Two runs on one session would both finish by moving `active_answer_id`, and which
    branch the user is left on would be decided by whichever answer happened to land
    last. 409 rather than queueing: the client is already reading a thread, and the
    honest thing is to say so rather than to accept work it cannot see.
    """
    if chat_runner.session_is_busy(session_id):
        raise ApiError(
            status.HTTP_409_CONFLICT,
            CHAT_SESSION_BUSY,
            "This conversation is already generating an answer.",
        )


async def _owned_message(
    chat_repo: ChatDep, user: CurrentUser, message_id: uuid.UUID
) -> tuple[ChatMessage, ChatSession]:
    """Load a question the user may see, with its session, or 404.

    The ownership question is asked of the *session*, never of the message: that is
    what keeps every permission decision in `api/auth.py` (constraint 6). A question
    in a session the user cannot see is a 404, same as one that does not exist.
    """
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
