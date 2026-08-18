# /tests/conftest.py
"""Fixtures shared by the whole suite.

The database here is in-memory SQLite, not Postgres: the unit tests must run on a
clean checkout with no Docker. That is affordable because every model is written to
render on both dialects — JSON columns via `.with_variant(JSONB, "postgresql")`,
UUIDs via SQLAlchemy's dialect-aware `Uuid`. The Postgres-specific behavior that
SQLite cannot stand in for lives in tests/integration/ and skips when the stack is down.
"""

from collections.abc import AsyncIterator

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from models import Base


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    """A fresh schema per test.

    StaticPool is not an optimization: `:memory:` gives every *connection* its own
    empty database, so without a single shared connection the session that writes a
    row and the session that reads it would be looking at different databases.
    """
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )

    # SQLite ignores foreign keys unless a connection turns them on for itself —
    # without this, a referential-integrity mistake in a model would pass the unit
    # suite and only surface later, against real Postgres.
    @event.listens_for(engine.sync_engine, "connect")
    def _enable_sqlite_foreign_keys(dbapi_connection: object, _connection_record: object) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture
async def session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
