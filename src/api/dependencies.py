# /src/api/dependencies.py

from collections.abc import AsyncIterator, Callable
from typing import TYPE_CHECKING, Annotated, Any, Protocol, runtime_checkable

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
    page_size: Annotated[
        int, Query(ge=1, le=100, description="The number of items per page.")
    ] = 10,
) -> PageParams:
    return PageParams(page=page, page_size=page_size)


def _from_state(attr: str, default: Any = ...) -> Callable[[Request], Any]:
    """A dependency that reads one attribute off `app.state`."""

    def dependency(request: Request) -> Any:
        if default is ...:
            return getattr(request.app.state, attr)
        return getattr(request.app.state, attr, default)

    dependency.__name__ = f"get_{attr}"
    return dependency


get_settings_from_state = _from_state("settings")
get_vector_store = _from_state("vector_store")
get_storage = _from_state("storage")
get_chat_stream = _from_state("chat_stream")
get_chat_runner = _from_state("chat_runner")
get_answer_engine = _from_state("answer_engine")
get_question_suggester = _from_state("question_suggester", None)
get_chat_session_factory = _from_state("chat_session_factory")
get_queue = _from_state("queue")
get_identity_verifier = _from_state("identity_verifier")


def get_session_titler(request: Request) -> "SessionTitlerProtocol":
    """Names a session from its first question."""
    titler = getattr(request.app.state, "session_titler", None)
    if titler is None or not hasattr(titler, "title"):
        from services.chat_answers import TruncatingTitler

        return TruncatingTitler()
    return titler


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One session per request, closed when the request ends."""
    async with request.app.state.database.session() as session:
        yield session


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
