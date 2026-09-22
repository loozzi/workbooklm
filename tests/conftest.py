# /tests/conftest.py
"""Fixtures shared by the whole suite.

The database here is in-memory SQLite, not Postgres: the unit tests must run on a
clean checkout with no Docker. That is affordable because every model is written to
render on both dialects — JSON columns via `.with_variant(JSONB, "postgresql")`,
UUIDs via SQLAlchemy's dialect-aware `Uuid`. The Postgres-specific behavior that
SQLite cannot stand in for lives in tests/integration/ and skips when the stack is down.
"""

import os
from collections.abc import AsyncIterator

# Before anything builds a `Settings`: integration tests read the developer's src/.env,
# and with tracing enabled there, the first app they create registers a real exporter
# for the whole process — after which every unit test that runs an answer or an ingest
# ships its fake spans to the developer's Phoenix, as rootless `retrieve` and
# `ingest.source` traces mixed into real traffic. An environment variable outranks
# the .env file in pydantic-settings, so this wins without touching the file.
# `tests/unit/common/test_tracing.py` passes `TracingSettings` explicitly and is
# unaffected.
os.environ["WORKBOOKLM_TRACING__ENABLED"] = "false"

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from api.app import create_app
from api.dependencies import get_session
from config import AuthSettings, Settings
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


BOOTSTRAP_ADMIN_EMAIL = "boss@example.com"


def dev_token(email: str) -> str:
    return f"dev:{email}"


def auth_header(email: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {dev_token(email)}"}


@pytest.fixture
def settings() -> Settings:
    """_env_file=None so a developer's src/.env cannot decide whether tests pass."""
    return Settings(
        _env_file=None,
        environment="test",
        auth=AuthSettings(
            enabled=True,
            provider="dev",
            bootstrap_admin_emails=[BOOTSTRAP_ADMIN_EMAIL],
        ),
    )


@pytest.fixture
async def client(settings: Settings, session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """An app wired to the in-memory database, driven without its lifespan.

    ASGITransport rather than TestClient on purpose: lifespan is what opens Postgres,
    Qdrant and MinIO, and these tests must not need any of them. get_session is
    overridden to hand out the test session, so app.state.database is never touched.
    """
    app = create_app(settings)

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = _session_override
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
