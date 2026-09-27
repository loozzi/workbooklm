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
    from services.chat_answers import (
        AnswerEngineProtocol,
        FollowupSuggesterProtocol,
        SessionFactory,
        SessionTitlerProtocol,
    )
from services.storage import ObjectStorage


@runtime_checkable
class ManagedClient(Protocol):
    """What every infrastructure wrapper in services/ (and VectorStore) has in common."""

    async def connect(self) -> None: ...

    async def close(self) -> None: ...

    async def ping(self) -> bool: ...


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
    """Settings as the app was built with — not get_settings() directly."""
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
    """The thing that turns a question into events."""
    return request.app.state.answer_engine


def get_session_titler(request: Request) -> "SessionTitlerProtocol":
    """Names a session from its first question."""
    titler = getattr(request.app.state, "session_titler", None)
    if titler is None or not hasattr(titler, "title"):
        from services.chat_answers import TruncatingTitler

        return TruncatingTitler()
    return titler


def get_question_suggester(request: Request) -> "FollowupSuggesterProtocol | None":
    """Offers follow-up questions after an answer, or None when nothing should."""
    return getattr(request.app.state, "question_suggester", None)


def get_chat_session_factory(request: Request) -> "SessionFactory":
    """Opens a database session for a background run."""
    return request.app.state.chat_session_factory


def get_queue(request: Request) -> QueueClient:
    return request.app.state.queue

async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One session per request, closed when the request ends."""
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
