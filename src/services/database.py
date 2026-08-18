# /src/services/database.py

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from config import DatabaseSettings


class Database:
    """Async engine + session factory with an explicit lifecycle.

    Whoever opens it closes it: the API from its lifespan, the worker from
    on_startup/on_shutdown, the CLI via `async with`. No global state.
    """

    def __init__(self, settings: DatabaseSettings) -> None:
        self._settings = settings
        self._engine: AsyncEngine | None = None
        self._sessionmaker: async_sessionmaker[AsyncSession] | None = None

    async def connect(self) -> None:
        """Build the engine and the session factory. Calling it again is a no-op.

        No real connection is opened here — SQLAlchemy connects lazily on first use.
        To find out whether Postgres is alive, call ping().
        """
        if self._engine is not None:
            return
        self._engine = create_async_engine(
            self._settings.dsn,
            pool_size=self._settings.pool_size,
            echo=self._settings.echo,
            pool_pre_ping=True,
        )
        self._sessionmaker = async_sessionmaker(self._engine, expire_on_commit=False)

    async def close(self) -> None:
        if self._engine is None:
            return
        await self._engine.dispose()
        self._engine = None
        self._sessionmaker = None

    @property
    def engine(self) -> AsyncEngine:
        if self._engine is None:
            raise RuntimeError("Database.connect() must be awaited before using engine")
        return self._engine

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """Open a session. Committing is the caller's job — this class holds no business logic."""
        if self._sessionmaker is None:
            raise RuntimeError("Database.connect() must be awaited before calling session()")
        async with self._sessionmaker() as session:
            yield session

    async def ping(self) -> bool:
        """True if Postgres answers SELECT 1. Swallows errors because this is a health check."""
        engine = self.engine
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception:
            return False
        return True

    async def __aenter__(self) -> "Database":
        await self.connect()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()
