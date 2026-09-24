# /src/api/dependencies.py

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Annotated, Protocol, runtime_checkable

from fastapi import Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from common.pagination import PageParams
from config import Settings
from rag.retrieval.vector_store import VectorStore
from services.chat_runner import ChatRunner
from services.chat_stream import ChatStream
from services.identity import IdentityVerifier
from services.queue import QueueClient

if TYPE_CHECKING:
    # Type-only: services.chat_answers reaches repo.chat, which imports SessionDep
    # from this module. Importing it for real here would close that loop at import
    # time. Nothing below needs the runtime object — these dependencies only read
    # what lifespan already put on app.state.
    from services.chat_answers import (
        AnswerEngineProtocol,
        FollowupSuggesterProtocol,
        SessionFactory,
        SessionTitlerProtocol,
    )
from services.storage import ObjectStorage


@runtime_checkable
class ManagedClient(Protocol):
    """What every infrastructure wrapper in services/ (and VectorStore) has in common.

    The lifespan opens and closes them through this shape, and /health probes them
    through it, so adding a dependency means registering it in one place rather than
    editing both.
    """

    async def connect(self) -> None: ...

    async def close(self) -> None: ...

    async def ping(self) -> bool: ...


# Health-check name -> attribute on app.state. The names are what /health reports.
MANAGED_CLIENTS: dict[str, str] = {
    "chat_stream": "chat_stream",
    "postgres": "database",
    "qdrant": "vector_store",
    "queue": "queue",
    "storage": "storage",
}


def managed_clients(app) -> dict[str, ManagedClient]:
    """The live clients held by the running app, keyed by their health-check name."""
    return {name: getattr(app.state, attr) for name, attr in MANAGED_CLIENTS.items()}


def get_pagination_params(
    page: Annotated[int, Query(ge=1, description="The page number (1-based).")] = 1,
    page_size: Annotated[int, Query(
        ge=1, 
        le=100, 
        description="The number of items per page.")] = 10,
) -> PageParams:
    """The pagination parameters the caller requested, or the defaults."""
    return PageParams(
        page=page,
        page_size=page_size,
    )


def get_settings_from_state(request: Request) -> Settings:
    """Settings as the app was built with — not get_settings() directly.

    create_app() accepts injected settings, and a handler reading the cached global
    instead would silently disagree with the clients the lifespan actually opened.
    """
    return request.app.state.settings


def get_database(request: Request) -> AsyncSession:
    return request.app.state.database


def get_vector_store(request: Request) -> VectorStore:
    return request.app.state.vector_store


def get_storage(request: Request) -> ObjectStorage:
    return request.app.state.storage

def get_chat_stream(request: Request) -> ChatStream:
    return request.app.state.chat_stream


def get_chat_runner(request: Request) -> ChatRunner:
    return request.app.state.chat_runner


def get_answer_engine(request: Request) -> "AnswerEngineProtocol":
    """The thing that turns a question into events.

    Read off app.state rather than constructed here so a test can install a scripted
    one, and so replacing the placeholder with GenerationService is a single line in
    `_build_clients`.
    """
    return request.app.state.answer_engine


def get_session_titler(request: Request) -> "SessionTitlerProtocol":
    """Names a session from its first question.

    Falls back to cutting the question when lifespan installed none — which is every
    test app, since tests run without lifespan: a scripted engine has no `title`, and
    a real model must never be reached from the unit suite.
    """
    titler = getattr(request.app.state, "session_titler", None)
    if titler is None or not hasattr(titler, "title"):
        # Imported here: services.chat_answers imports this module (see above).
        from services.chat_answers import TruncatingTitler

        return TruncatingTitler()
    return titler


def get_question_suggester(request: Request) -> "FollowupSuggesterProtocol | None":
    """Offers follow-up questions after an answer, or None when nothing should.

    None rather than a do-nothing stand-in: a test app installs none, and a run with
    no suggester simply sends no `suggestions` event — which is also what the
    placeholder engine and `suggestions.followup_count = 0` mean.
    """
    return getattr(request.app.state, "question_suggester", None)


def get_chat_session_factory(request: Request) -> "SessionFactory":
    """Opens a database session for a background run.

    Not `get_session`: that one is closed when the request ends, and a chat run
    deliberately outlives its request.
    """
    return request.app.state.chat_session_factory


def get_queue(request: Request) -> QueueClient:
    return request.app.state.queue

async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One session per request, closed when the request ends.

    Committing is the caller's job — Database holds no business logic and neither
    does this.
    """
    async with request.app.state.database.session() as session:
        yield session


def get_identity_verifier(request: Request) -> IdentityVerifier | None:
    """None when auth is switched off — there is no token to verify."""
    return request.app.state.identity_verifier


PageParamsDep = Annotated[PageParams, Depends(get_pagination_params)]
QueueDep = Annotated[QueueClient, Depends(get_queue)]
SettingsDep = Annotated[Settings, Depends(get_settings_from_state)]
SessionDep = Annotated[AsyncSession, Depends(get_session)]
StorageDep = Annotated[ObjectStorage, Depends(get_storage)]
ChatStreamDep = Annotated[ChatStream, Depends(get_chat_stream)]
ChatRunnerDep = Annotated[ChatRunner, Depends(get_chat_runner)]
AnswerEngineDep = Annotated["AnswerEngineProtocol", Depends(get_answer_engine)]
ChatSessionFactoryDep = Annotated["SessionFactory", Depends(get_chat_session_factory)]
SessionTitlerDep = Annotated["SessionTitlerProtocol", Depends(get_session_titler)]
QuestionSuggesterDep = Annotated[
    "FollowupSuggesterProtocol | None", Depends(get_question_suggester)
]
VectorStoreDep = Annotated[VectorStore, Depends(get_vector_store)]
VerifierDep = Annotated[IdentityVerifier | None, Depends(get_identity_verifier)]
