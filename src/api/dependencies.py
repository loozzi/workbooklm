# /src/api/dependencies.py

from collections.abc import AsyncIterator
from typing import Annotated, Protocol, runtime_checkable

from fastapi import Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from common.pagination import PageParams
from config import Settings
from rag.retrieval.vector_store import VectorStore
from services.identity import IdentityVerifier
from services.queue import QueueClient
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
VectorStoreDep = Annotated[VectorStore, Depends(get_vector_store)]
VerifierDep = Annotated[IdentityVerifier | None, Depends(get_identity_verifier)]
