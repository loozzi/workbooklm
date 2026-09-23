# /tests/unit/api/test_chat_retry.py
"""Retrying an answer, and switching between the attempts (D40).

The three things a branching transcript has to get right, over HTTP:

1. A retry adds a variant instead of replacing the answer.
2. Switching back to an earlier variant brings its follow-up turns back with it —
   the branch was never deleted, only left.
3. The question a retry answers is given to the model *without* the answer being
   retried, or the retry is an edit of the previous attempt rather than a fresh one.

The answer engine is a fake that counts its calls and reports the history it was
handed, because none of this is about what a model says.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest
from conftest import auth_header
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from test_chat_stream_endpoint import FakeRedis

from api.app import create_app
from api.dependencies import get_session
from config import Settings
from models import Base
from services.chat_runner import ChatRunner
from services.chat_stream import ChatStream

OWNER = "retry-owner@example.com"
STRANGER = "retry-stranger@example.com"


class CountingEngine:
    """Answers "answer N", and remembers the history it was given for each call."""

    def __init__(self) -> None:
        self.calls = 0
        self.histories: list[list[tuple[str, str]]] = []
        self.done = asyncio.Event()

    async def answer(self, question: str, **options: object) -> AsyncIterator[tuple[str, dict]]:
        self.calls += 1
        history = options.get("history") or []
        self.histories.append([(turn.role, turn.content) for turn in history])
        yield "token", {"text": f"answer {self.calls}"}
        self.done.set()

    async def title(self, question: str, **_: object) -> str:
        return "Titled"


@pytest.fixture
async def engine(tmp_path) -> AsyncIterator[AsyncEngine]:
    """File-backed SQLite: the asking request and the background run need the
    database at the same time, which one shared connection cannot serve."""
    db_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/retry.db")

    @event.listens_for(db_engine.sync_engine, "connect")
    def _enable_sqlite_foreign_keys(dbapi_connection, _record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with db_engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield db_engine
    await db_engine.dispose()


@pytest.fixture
def answer_engine() -> CountingEngine:
    return CountingEngine()


@pytest.fixture
async def gateway(
    settings: Settings,
    engine: AsyncEngine,
    session: AsyncSession,
    answer_engine: CountingEngine,
) -> AsyncIterator[AsyncClient]:
    app = create_app(settings)

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield session

    stream = ChatStream(dsn="redis://unused")
    stream._client = FakeRedis()
    app.state.chat_stream = stream
    app.state.chat_runner = ChatRunner(stream)
    app.state.answer_engine = answer_engine
    app.state.chat_session_factory = async_sessionmaker(engine, expire_on_commit=False)

    app.dependency_overrides[get_session] = _session_override
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    await app.state.chat_runner.drain(timeout=5)


async def a_notebook(client: AsyncClient) -> str:
    response = await client.post(
        "/notebooks", json={"name": "Branchy"}, headers=auth_header(OWNER)
    )
    return response.json()["id"]


async def ask(client: AsyncClient, notebook_id: str, message: str, session_id: str | None = None):
    """Ask, and wait for the run to finish writing — the POST returns before it does."""
    body: dict[str, object] = {"message": message}
    if session_id is not None:
        body["session_id"] = session_id
    response = await client.post(
        f"/notebooks/{notebook_id}/chat", json=body, headers=auth_header(OWNER)
    )
    await _settle(client, response.json()["thread_id"])
    return response.json()


async def retry(client: AsyncClient, message_id: str, *, email: str = OWNER):
    return await client.post(
        f"/chat/messages/{message_id}/retry", json={}, headers=auth_header(email)
    )


async def _settle(client: AsyncClient, thread_id: str) -> None:
    runner = client._transport.app.state.chat_runner  # type: ignore[attr-defined]
    await runner.wait_for(uuid.UUID(thread_id))


async def transcript(client: AsyncClient, session_id: str) -> list[dict]:
    response = await client.get(
        f"/chat/sessions/{session_id}/messages", headers=auth_header(OWNER)
    )
    return response.json()["items"]


def said(rows: list[dict]) -> list[tuple[str, str]]:
    return [(row["role"], row["content"]) for row in rows]


async def test_a_retry_adds_a_variant_rather_than_replacing_the_answer(gateway, answer_engine):
    notebook_id = await a_notebook(gateway)
    asked = await ask(gateway, notebook_id, "Q1")
    rows = await transcript(gateway, asked["session_id"])
    question_id = rows[0]["id"]

    response = await retry(gateway, question_id)
    assert response.status_code == 202
    await _settle(gateway, response.json()["thread_id"])

    rows = await transcript(gateway, asked["session_id"])
    assert said(rows) == [("user", "Q1"), ("assistant", "answer 2")]
    answer = rows[1]
    assert answer["variant_index"] == 2
    # Both attempts are offered, so the client can draw "2 / 2" and switch back.
    assert [variant["variant_index"] for variant in answer["variants"]] == [1, 2]


async def test_switching_back_to_a_variant_brings_its_branch_with_it(gateway):
    notebook_id = await a_notebook(gateway)
    asked = await ask(gateway, notebook_id, "Q1")
    session_id = asked["session_id"]
    await ask(gateway, notebook_id, "Q2", session_id)

    rows = await transcript(gateway, session_id)
    first_answer = rows[1]["id"]
    question_id = rows[0]["id"]

    # Retry Q1: the conversation jumps to a branch where Q2 never happened.
    retried = await retry(gateway, question_id)
    await _settle(gateway, retried.json()["thread_id"])
    assert said(await transcript(gateway, session_id)) == [
        ("user", "Q1"),
        ("assistant", "answer 3"),
    ]

    # Ask something else on the new branch.
    await ask(gateway, notebook_id, "Q2-other", session_id)
    assert [row["content"] for row in await transcript(gateway, session_id)] == [
        "Q1", "answer 3", "Q2-other", "answer 4",
    ]

    # Switching back must restore Q2, not truncate the branch at the answer.
    response = await gateway.patch(
        f"/chat/sessions/{session_id}/active-answer",
        json={"answer_id": first_answer},
        headers=auth_header(OWNER),
    )
    assert response.status_code == 200
    assert [row["content"] for row in await transcript(gateway, session_id)] == [
        "Q1", "answer 1", "Q2", "answer 2",
    ]


async def test_a_retry_is_not_given_the_answer_it_is_retrying(gateway, answer_engine):
    """The one that makes a retry a retry rather than an edit.

    History for the retried question must stop at its parent. Handed its own
    previous attempt, the model revises that text instead of answering afresh.
    """
    notebook_id = await a_notebook(gateway)
    asked = await ask(gateway, notebook_id, "Q1")
    await ask(gateway, notebook_id, "Q2", asked["session_id"])
    rows = await transcript(gateway, asked["session_id"])

    answer_engine.histories.clear()
    retried = await retry(gateway, rows[2]["id"])  # retry Q2
    await _settle(gateway, retried.json()["thread_id"])

    # Q1 and its answer, and nothing of Q2's own first attempt.
    assert answer_engine.histories[-1] == [("user", "Q1"), ("assistant", "answer 1")]


async def test_a_retry_does_not_rename_the_session(gateway):
    """D37: a session is titled once, by its first answer. A retry is not that."""
    notebook_id = await a_notebook(gateway)
    asked = await ask(gateway, notebook_id, "Q1")
    sessions = await gateway.get(
        f"/notebooks/{notebook_id}/chat/sessions", headers=auth_header(OWNER)
    )
    before = sessions.json()["items"][0]["title"]

    await gateway.patch(
        f"/chat/sessions/{asked['session_id']}",
        json={"title": "Chosen by hand"},
        headers=auth_header(OWNER),
    )
    rows = await transcript(gateway, asked["session_id"])
    retried = await retry(gateway, rows[0]["id"])
    await _settle(gateway, retried.json()["thread_id"])

    sessions = await gateway.get(
        f"/notebooks/{notebook_id}/chat/sessions", headers=auth_header(OWNER)
    )
    assert before is not None
    assert sessions.json()["items"][0]["title"] == "Chosen by hand"


async def test_retrying_someone_elses_message_is_a_404(gateway):
    notebook_id = await a_notebook(gateway)
    asked = await ask(gateway, notebook_id, "Q1")
    rows = await transcript(gateway, asked["session_id"])

    response = await retry(gateway, rows[0]["id"], email=STRANGER)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CHAT_SESSION_NOT_FOUND"


async def test_retrying_a_message_that_does_not_exist_is_a_404(gateway):
    response = await retry(gateway, str(uuid.uuid4()))
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CHAT_MESSAGE_NOT_FOUND"


async def test_an_answer_from_another_session_cannot_be_made_active(gateway):
    notebook_id = await a_notebook(gateway)
    one = await ask(gateway, notebook_id, "Q1")
    two = await ask(gateway, notebook_id, "Other")
    other_answer = (await transcript(gateway, two["session_id"]))[1]["id"]

    response = await gateway.patch(
        f"/chat/sessions/{one['session_id']}/active-answer",
        json={"answer_id": other_answer},
        headers=auth_header(OWNER),
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CHAT_ANSWER_NOT_FOUND"


async def test_a_second_run_on_a_busy_session_is_refused(gateway, answer_engine):
    """Two runs would both move `active_answer_id`, and the branch the user lands on
    would be decided by whichever finished last."""
    notebook_id = await a_notebook(gateway)
    asked = await ask(gateway, notebook_id, "Q1")
    rows = await transcript(gateway, asked["session_id"])

    gate = asyncio.Event()

    async def slow_answer(question: str, **_: object) -> AsyncIterator[tuple[str, dict]]:
        await gate.wait()
        yield "token", {"text": "late"}

    answer_engine.answer = slow_answer  # type: ignore[method-assign]
    first = await retry(gateway, rows[0]["id"])
    assert first.status_code == 202

    second = await retry(gateway, rows[0]["id"])
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "CHAT_SESSION_BUSY"

    gate.set()
    await _settle(gateway, first.json()["thread_id"])
