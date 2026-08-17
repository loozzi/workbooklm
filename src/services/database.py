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
    """Async engine + session factory với vòng đời tường minh.

    Ai tạo thì người đó đóng: API gọi trong lifespan, worker gọi trong
    on_startup/on_shutdown, CLI dùng `async with`. Không có global state.
    """

    def __init__(self, settings: DatabaseSettings) -> None:
        self._settings = settings
        self._engine: AsyncEngine | None = None
        self._sessionmaker: async_sessionmaker[AsyncSession] | None = None

    async def connect(self) -> None:
        """Dựng engine và session factory. Gọi lại lần nữa là no-op.

        Không mở connection thật ở đây — SQLAlchemy nối lazy ở lần dùng đầu tiên.
        Muốn biết Postgres có sống không thì gọi ping().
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
            raise RuntimeError("Database.connect() phải được await trước khi dùng engine")
        return self._engine

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """Mở một session. Commit là việc của caller — lớp này không có business logic."""
        if self._sessionmaker is None:
            raise RuntimeError("Database.connect() phải được await trước khi gọi session()")
        async with self._sessionmaker() as session:
            yield session

    async def ping(self) -> bool:
        """True nếu Postgres trả lời được SELECT 1. Nuốt lỗi vì đây là health check."""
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
