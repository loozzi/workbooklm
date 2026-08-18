# /src/api/dependencies.py

from typing import Annotated, Protocol, runtime_checkable

from fastapi import Depends, Request

from config import Settings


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
    "storage": "storage",
}


def managed_clients(app) -> dict[str, ManagedClient]:
    """The live clients held by the running app, keyed by their health-check name."""
    return {name: getattr(app.state, attr) for name, attr in MANAGED_CLIENTS.items()}


def get_settings_from_state(request: Request) -> Settings:
    """Settings as the app was built with — not get_settings() directly.

    create_app() accepts injected settings, and a handler reading the cached global
    instead would silently disagree with the clients the lifespan actually opened.
    """
    return request.app.state.settings


def get_database(request: Request):
    return request.app.state.database


def get_vector_store(request: Request):
    return request.app.state.vector_store


def get_storage(request: Request):
    return request.app.state.storage


SettingsDep = Annotated[Settings, Depends(get_settings_from_state)]
