# /tests/unit/api/chat_rig.py
"""Shared rig for the chat gateway tests: a fake Redis, a real app, a real run.

Both chat suites — the SSE transport one and the branching one — need the same three
things and differ only in what the answer engine does. Keeping the rig here rather
than in one of the test modules is what stops the other from importing it: a test
module that imports another test module ties the two together for no reason, and
deleting the wrong one breaks the survivor.

Not named `conftest.py`, though it holds a fixture: a second module by that name
shadows the suite-wide one on `sys.path`, and every `from conftest import
auth_header` in this directory would resolve to the wrong file. Importing `engine`
into a test module is enough to register it as a fixture there.
"""

import asyncio
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from api.app import create_app
from api.dependencies import get_session
from config import Settings
from models import Base
from services.chat_runner import ChatRunner
from services.chat_stream import ChatStream


class FakeRedis:
    """Streams, hashes and expiry — enough for ChatStream, in this process."""

    def __init__(self) -> None:
        self.streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        self._sequence = 0
        self._arrival = asyncio.Event()

    async def xadd(self, key: str, fields: dict[str, str], **_: object) -> str:
        self._sequence += 1
        entry_id = f"1-{self._sequence}"
        self.streams.setdefault(key, []).append((entry_id, fields))
        self._arrival.set()
        self._arrival = asyncio.Event()
        return entry_id

    async def xread(
        self,
        streams: dict[str, str],
        count: int | None = None,
        block: int | None = None,
    ):
        key, last_id = next(iter(streams.items()))
        entries = [e for e in self.streams.get(key, []) if _after(e[0], last_id)]
        if not entries and block:
            arrival = self._arrival
            try:
                await asyncio.wait_for(arrival.wait(), timeout=block / 1000)
            except TimeoutError:
                return []
            entries = [e for e in self.streams.get(key, []) if _after(e[0], last_id)]
        return [(key, entries)] if entries else []

    async def expire(self, key: str, seconds: int) -> None: ...

    async def delete(self, key: str) -> None:
        self.streams.pop(key, None)

    async def hset(self, key: str, mapping: dict[str, str]) -> None:
        self.hashes[key] = dict(mapping)

    async def hgetall(self, key: str) -> dict[str, str]:
        return self.hashes.get(key, {})


def _after(entry_id: str, last_id: str) -> bool:
    if last_id == "0":
        return True
    return tuple(int(p) for p in entry_id.split("-")) > tuple(int(p) for p in last_id.split("-"))


@pytest.fixture
async def engine(tmp_path) -> AsyncIterator[AsyncEngine]:
    """A file-backed SQLite, overriding the in-memory one from the root conftest.

    The shared `:memory:` database is a single connection (StaticPool), and here two
    tasks need the database at once — the request that asks and the background run
    that answers. On one connection SQLite refuses the second commit ("SQL statements
    in progress"). A file gives each session its own connection, which is what
    Postgres does in production anyway.

    Only the chat gateway tests need this, so it is imported by them rather than
    applied to the whole directory; every other suite keeps the in-memory database.
    """
    db_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/gateway.db")

    @event.listens_for(db_engine.sync_engine, "connect")
    def _enable_sqlite_foreign_keys(dbapi_connection, _record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with db_engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield db_engine
    await db_engine.dispose()


async def open_gateway(
    settings: Settings,
    engine: AsyncEngine,
    session: AsyncSession,
    answer_engine: object,
) -> AsyncIterator[AsyncClient]:
    """A real app with a fake Redis and the given engine, drained on the way out.

    Written as a generator a fixture delegates to, rather than as a fixture taking
    the engine, because the engine is what each suite varies and a fixture cannot be
    parameterised by another module's fixture without naming it here.
    """
    app = create_app(settings)

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield session

    stream = ChatStream(dsn="redis://unused")
    stream._client = FakeRedis()
    app.state.chat_stream = stream
    app.state.chat_runner = ChatRunner(stream)
    app.state.answer_engine = answer_engine
    # A session of the run's own, like production: the request's session belongs to
    # a different task, and one AsyncSession shared by two tasks corrupts its state.
    app.state.chat_session_factory = async_sessionmaker(engine, expire_on_commit=False)

    app.dependency_overrides[get_session] = _session_override
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        client.app = app  # type: ignore[attr-defined]  # for the raw-ASGI disconnect test
        yield client
    # Drain rather than cancel, so a run still writing its answer finishes before the
    # database is disposed.
    await app.state.chat_runner.drain(timeout=5)
