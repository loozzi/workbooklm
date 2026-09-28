# /tests/unit/api/test_chat_stream_endpoint.py
"""The gateway over HTTP: ask, then read the thread — and keep reading after a drop.

Two endpoints, deliberately separate (D35). POST starts a run and returns a
`thread_id`; GET streams that thread's events as SSE. The separation is what makes
the disconnect test meaningful: the run is not the response, so hanging up on the
response cannot stop it.

The answer engine here is a controllable fake — real generation does not exist yet
(`GenerationService` is unwritten), and even once it does, these tests are about
transport, not about what a model says.
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator

import pytest
from chat_rig import engine, open_gateway  # noqa: F401 - `engine` is a fixture
from conftest import auth_header
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from config import Settings
from rag.schemas import CitationEvent, StatusEvent, StatusStage, TokenEvent
from services.chat_answers import AnswerEngineProtocol
from services.chat_events import EngineEvent

OWNER = "gateway-owner@example.com"
STRANGER = "gateway-stranger@example.com"


class ScriptedEngine(AnswerEngineProtocol):
    """Emits a fixed answer, optionally pausing so a test can disconnect mid-stream."""

    def __init__(self, *, tokens: list[str] | None = None, gate: asyncio.Event | None = None):
        self.tokens = tokens or ["Hello", " world"]
        self.gate = gate
        self.finished = asyncio.Event()
        self.at_gate = asyncio.Event()
        self.produced = 0
        self.options: dict[str, object] = {}

    async def answer(self, question: str, **options: object) -> AsyncIterator[EngineEvent]:
        self.options = options
        yield StatusEvent(stage=StatusStage.RETRIEVING)
        for index, token in enumerate(self.tokens):
            if self.gate is not None and index == 1:
                self.at_gate.set()
                await self.gate.wait()
            self.produced += 1
            yield TokenEvent(text=token)
        yield CitationEvent(
            index=1,
            claim="A claim",
            source_chunk_ids=[uuid.uuid4()],
            source_ids=[uuid.uuid4()],
            confidence=0.9,
            verified=True,
        )
        self.finished.set()


@pytest.fixture
def answer_engine() -> ScriptedEngine:
    return ScriptedEngine()


@pytest.fixture
async def gateway(
    settings: Settings,
    # Shadows the imported fixture of the same name on purpose: the name is what
    # makes it override the suite-wide in-memory `engine`, and therefore what puts
    # the request's `session` on the same file-backed database as the run.
    engine: AsyncEngine,  # noqa: F811
    session: AsyncSession,
    answer_engine: ScriptedEngine,
) -> AsyncIterator[AsyncClient]:
    async for client in open_gateway(settings, engine, session, answer_engine):
        yield client


async def a_notebook(client: AsyncClient) -> str:
    response = await client.post(
        "/notebooks", json={"name": "Chatty"}, headers=auth_header(OWNER)
    )
    return response.json()["id"]


async def ask(client: AsyncClient, notebook_id: str, message: str = "What is it?"):
    return await client.post(
        f"/notebooks/{notebook_id}/chat",
        json={"message": message},
        headers=auth_header(OWNER),
    )


def parse_sse(body: str) -> list[tuple[str, dict]]:
    """(event, data) per SSE frame, in order."""
    events = []
    for block in body.strip().split("\n\n"):
        if not block.strip():
            continue
        fields = dict(
            line.split(": ", 1) for line in block.splitlines() if ": " in line
        )
        if "event" in fields:
            events.append((fields["event"], json.loads(fields["data"])))
    return events


@pytest.mark.asyncio
async def test_asking_returns_a_thread_to_read(gateway: AsyncClient) -> None:
    notebook_id = await a_notebook(gateway)

    response = await ask(gateway, notebook_id)

    assert response.status_code == 202
    body = response.json()
    assert uuid.UUID(body["thread_id"])
    assert uuid.UUID(body["session_id"])


@pytest.mark.asyncio
async def test_the_stream_replays_the_documented_events(
    gateway: AsyncClient, answer_engine: ScriptedEngine
) -> None:
    """Event names and payload keys are the contract in architecture.md §7.2."""
    notebook_id = await a_notebook(gateway)
    thread_id = (await ask(gateway, notebook_id)).json()["thread_id"]
    await answer_engine.finished.wait()

    body = (await gateway.get(f"/chat/threads/{thread_id}/events", headers=auth_header(OWNER))).text

    events = parse_sse(body)
    assert [name for name, _ in events] == [
        "status", "token", "token", "citation", "answered", "title", "done",
    ]
    assert events[1][1] == {"text": "Hello"}
    citation = dict(events[3][1])
    assert set(citation) == {
        "index", "claim", "source_chunk_ids", "source_ids", "confidence", "verified",
    }
    # `answered` names the row before `done` does: the client may unlock on it.
    assert events[4][1]["answer_id"] == events[-1][1]["answer_id"]
    assert set(events[-1][1]) >= {"session_id", "answer_id"}


@pytest.mark.asyncio
async def test_a_disconnect_does_not_stop_the_answer(
    gateway: AsyncClient, answer_engine: ScriptedEngine
) -> None:
    """The bug this architecture exists to prevent: hanging up must not cost the run.

    Driven as raw ASGI rather than through the test client, because
    `httpx.ASGITransport` collects the whole response before handing it back — it
    cannot show a half-read stream, and it would deadlock against a run that is
    deliberately paused. Here `http.disconnect` is delivered the way a real client
    vanishing delivers it.

    The engine is held at its second token until the disconnect has happened, so
    tokens two and three are produced with nobody listening at all.
    """
    gate = asyncio.Event()
    answer_engine.gate = gate
    answer_engine.tokens = ["one", "two", "three"]
    notebook_id = await a_notebook(gateway)
    thread_id = (await ask(gateway, notebook_id)).json()["thread_id"]

    app = gateway.app  # type: ignore[attr-defined]
    frames: list[bytes] = []
    got_a_frame = asyncio.Event()
    hang_up = asyncio.Event()

    async def receive() -> dict:
        await hang_up.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        if message["type"] == "http.response.body" and message.get("body"):
            frames.append(message["body"])
            got_a_frame.set()

    reader = asyncio.create_task(app(_sse_scope(thread_id), receive, send))
    await asyncio.wait_for(got_a_frame.wait(), timeout=5)

    hang_up.set()
    await asyncio.wait_for(reader, timeout=5)

    # The reader is gone. Everything after this point is produced for nobody.
    gate.set()
    await asyncio.wait_for(answer_engine.finished.wait(), timeout=5)
    await app.state.chat_runner.wait_for(uuid.UUID(thread_id))

    assert answer_engine.produced == 3
    replay = parse_sse(
        (
            await gateway.get(
                f"/chat/threads/{thread_id}/events", headers=auth_header(OWNER)
            )
        ).text
    )
    assert [name for name, _ in replay][-1] == "done"
    assert [name for name, _ in replay].count("token") == 3


def _sse_scope(thread_id: str) -> dict:
    """A minimal HTTP scope for the events endpoint, authenticated as the owner."""
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.1"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": f"/chat/threads/{thread_id}/events",
        "raw_path": f"/chat/threads/{thread_id}/events".encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"test"),
            (b"authorization", auth_header(OWNER)["Authorization"].encode()),
        ],
        "client": ("127.0.0.1", 1234),
        "server": ("test", 80),
    }


@pytest.mark.asyncio
async def test_reconnecting_resumes_after_the_last_event_seen(
    gateway: AsyncClient, answer_engine: ScriptedEngine
) -> None:
    notebook_id = await a_notebook(gateway)
    thread_id = (await ask(gateway, notebook_id)).json()["thread_id"]
    await answer_engine.finished.wait()

    everything = await gateway.get(
        f"/chat/threads/{thread_id}/events", headers=auth_header(OWNER)
    )
    first_id = next(
        line.split(": ", 1)[1]
        for line in everything.text.splitlines()
        if line.startswith("id: ")
    )

    resumed = await gateway.get(
        f"/chat/threads/{thread_id}/events",
        headers={"Last-Event-ID": first_id, **auth_header(OWNER)},
    )

    assert [name for name, _ in parse_sse(resumed.text)] == [
        "token", "token", "citation", "answered", "title", "done",
    ]


@pytest.mark.asyncio
async def test_a_stranger_cannot_read_a_thread(
    gateway: AsyncClient, answer_engine: ScriptedEngine
) -> None:
    notebook_id = await a_notebook(gateway)
    thread_id = (await ask(gateway, notebook_id)).json()["thread_id"]
    await answer_engine.finished.wait()

    response = await gateway.get(
        f"/chat/threads/{thread_id}/events", headers=auth_header(STRANGER)
    )

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_an_unknown_thread_is_a_404(gateway: AsyncClient) -> None:
    response = await gateway.get(
        f"/chat/threads/{uuid.uuid4()}/events", headers=auth_header(OWNER)
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CHAT_THREAD_NOT_FOUND"


@pytest.mark.asyncio
async def test_the_question_is_persisted_before_the_answer_starts(
    gateway: AsyncClient, answer_engine: ScriptedEngine
) -> None:
    """A refresh immediately after asking must show the question, not an empty session."""
    notebook_id = await a_notebook(gateway)
    body = (await ask(gateway, notebook_id, "Why is the sky blue?")).json()

    history = await gateway.get(
        f"/chat/sessions/{body['session_id']}/messages", headers=auth_header(OWNER)
    )

    assert history.json()[0]["content"] == "Why is the sky blue?"


@pytest.mark.asyncio
async def test_the_answer_is_persisted_when_the_run_finishes(
    gateway: AsyncClient, answer_engine: ScriptedEngine
) -> None:
    notebook_id = await a_notebook(gateway)
    body = (await ask(gateway, notebook_id)).json()
    await answer_engine.finished.wait()
    # Drain the thread so the run has written its message before history is read.
    await gateway.get(
        f"/chat/threads/{body['thread_id']}/events", headers=auth_header(OWNER)
    )

    history = await gateway.get(
        f"/chat/sessions/{body['session_id']}/messages", headers=auth_header(OWNER)
    )

    messages = history.json()
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[1]["content"] == "Hello world"
    assert messages[1]["citations"][0]["claim"] == "A claim"


@pytest.mark.asyncio
async def test_stopping_ends_the_thread_and_keeps_what_was_said(
    gateway: AsyncClient, answer_engine: ScriptedEngine
) -> None:
    """Stop is not a cancel: the user keeps the part of the answer they already read.

    The signal is checked *after* a yield, so the token in flight when Stop arrives
    still counts — it was already produced and already sent. What Stop prevents is
    everything after it, here the third token.
    """
    gate = asyncio.Event()
    answer_engine.gate = gate
    answer_engine.tokens = ["one ", "two ", "three"]
    notebook_id = await a_notebook(gateway)
    body = (await ask(gateway, notebook_id)).json()
    thread_id = body["thread_id"]
    runner = gateway.app.state.chat_runner  # type: ignore[attr-defined]

    await asyncio.wait_for(answer_engine.at_gate.wait(), timeout=5)
    stop_call = asyncio.create_task(
        gateway.delete(f"/chat/threads/{thread_id}", headers=auth_header(OWNER))
    )
    # Released only once the stop is actually registered, so the outcome does not
    # depend on which coroutine the loop happens to resume first.
    while not runner.stop_requested(uuid.UUID(thread_id)):
        await asyncio.sleep(0)
    gate.set()
    stopped = await stop_call
    await runner.wait_for(uuid.UUID(thread_id))

    assert stopped.status_code == 204
    assert answer_engine.produced == 2  # "three" was never generated
    name, payload = parse_sse(
        (
            await gateway.get(
                f"/chat/threads/{thread_id}/events", headers=auth_header(OWNER)
            )
        ).text
    )[-1]
    assert name == "done"
    assert payload["stopped"] is True

    history = await gateway.get(
        f"/chat/sessions/{body['session_id']}/messages", headers=auth_header(OWNER)
    )
    answer = history.json()[1]
    assert answer["content"] == "one two"
    assert answer["stopped"] is True


@pytest.mark.asyncio
async def test_a_finished_answer_is_not_marked_stopped(
    gateway: AsyncClient, answer_engine: ScriptedEngine
) -> None:
    notebook_id = await a_notebook(gateway)
    body = (await ask(gateway, notebook_id)).json()
    await answer_engine.finished.wait()
    await gateway.app.state.chat_runner.wait_for(uuid.UUID(body["thread_id"]))  # type: ignore[attr-defined]

    history = await gateway.get(
        f"/chat/sessions/{body['session_id']}/messages", headers=auth_header(OWNER)
    )

    assert history.json()[1]["stopped"] is False


@pytest.mark.asyncio
async def test_stopping_a_stranger_s_thread_is_a_404(
    gateway: AsyncClient, answer_engine: ScriptedEngine
) -> None:
    notebook_id = await a_notebook(gateway)
    thread_id = (await ask(gateway, notebook_id)).json()["thread_id"]

    response = await gateway.delete(
        f"/chat/threads/{thread_id}", headers=auth_header(STRANGER)
    )

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_stopping_twice_is_harmless(
    gateway: AsyncClient, answer_engine: ScriptedEngine
) -> None:
    """The button is clickable until the UI notices the thread ended."""
    notebook_id = await a_notebook(gateway)
    thread_id = (await ask(gateway, notebook_id)).json()["thread_id"]

    first = await gateway.delete(f"/chat/threads/{thread_id}", headers=auth_header(OWNER))
    second = await gateway.delete(f"/chat/threads/{thread_id}", headers=auth_header(OWNER))

    assert (first.status_code, second.status_code) == (204, 204)


@pytest.mark.asyncio
async def test_a_session_from_another_notebook_is_a_404(gateway: AsyncClient) -> None:
    """A session belongs to one notebook: continuing it from another notebook's URL
    would retrieve from one corpus and write the turn into the other's history."""
    notebook_a = await a_notebook(gateway)
    notebook_b = await a_notebook(gateway)
    session_b = (await ask(gateway, notebook_b)).json()["session_id"]

    response = await gateway.post(
        f"/notebooks/{notebook_a}/chat",
        json={"message": "Crossing over?", "session_id": session_b},
        headers=auth_header(OWNER),
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CHAT_SESSION_NOT_FOUND"
    history = await gateway.get(
        f"/chat/sessions/{session_b}/messages", headers=auth_header(OWNER)
    )
    assert "Crossing over?" not in [m["content"] for m in history.json()]


@pytest.mark.asyncio
async def test_asking_without_source_ids_searches_every_source(
    gateway: AsyncClient, answer_engine: ScriptedEngine
) -> None:
    notebook_id = await a_notebook(gateway)
    await ask(gateway, notebook_id)
    await answer_engine.finished.wait()

    assert answer_engine.options["source_ids"] is None


@pytest.mark.asyncio
async def test_source_ids_reach_the_engine(
    gateway: AsyncClient, answer_engine: ScriptedEngine
) -> None:
    """The source checkboxes in the UI: retrieval is scoped to the ticked subset."""
    notebook_id = await a_notebook(gateway)
    picked = [uuid.uuid4(), uuid.uuid4()]

    response = await gateway.post(
        f"/notebooks/{notebook_id}/chat",
        json={"message": "Only these?", "source_ids": [str(s) for s in picked]},
        headers=auth_header(OWNER),
    )
    await answer_engine.finished.wait()

    assert response.status_code == 202
    assert answer_engine.options["source_ids"] == picked


@pytest.mark.asyncio
async def test_an_empty_source_selection_is_refused(
    gateway: AsyncClient, answer_engine: ScriptedEngine
) -> None:
    """`[]` would retrieve nothing and still pay for an answer that says so."""
    notebook_id = await a_notebook(gateway)

    response = await gateway.post(
        f"/notebooks/{notebook_id}/chat",
        json={"message": "From nothing?", "source_ids": []},
        headers=auth_header(OWNER),
    )

    assert response.status_code == 422
    assert not answer_engine.finished.is_set()


# ── session titles (D37) ──────────────────────────────────────────────────────


class RecordingTitler:
    """A titler that answers from a script, or raises, or never answers."""

    def __init__(self, title: str = "Sky colour", *, error: Exception | None = None,
                 hang: bool = False) -> None:
        self._title = title
        self._error = error
        self._hang = hang
        self.questions: list[str] = []

    async def title(self, question: str, **_: object) -> str:
        self.questions.append(question)
        if self._hang:
            await asyncio.Event().wait()
        if self._error:
            raise self._error
        return self._title


async def thread_events(client: AsyncClient, thread_id: str) -> list[tuple[str, dict]]:
    return parse_sse(
        (await client.get(f"/chat/threads/{thread_id}/events", headers=auth_header(OWNER))).text
    )


async def session_title(client: AsyncClient, notebook_id: str, session_id: str) -> str | None:
    sessions = await client.get(
        f"/notebooks/{notebook_id}/chat/sessions", headers=auth_header(OWNER)
    )
    return next(s["title"] for s in sessions.json()["items"] if s["id"] == session_id)


@pytest.mark.asyncio
async def test_the_first_question_titles_the_session_before_done(
    gateway: AsyncClient, answer_engine: ScriptedEngine
) -> None:
    titler = RecordingTitler("Sky colour")
    gateway.app.state.session_titler = titler  # type: ignore[attr-defined]
    notebook_id = await a_notebook(gateway)
    body = (await ask(gateway, notebook_id, "Why is the sky blue?")).json()
    await answer_engine.finished.wait()

    events = await thread_events(gateway, body["thread_id"])

    assert events[-2] == ("title", {"session_id": body["session_id"], "title": "Sky colour"})
    assert events[-1][0] == "done"
    assert titler.questions == ["Why is the sky blue?"]
    assert await session_title(gateway, notebook_id, body["session_id"]) == "Sky colour"


@pytest.mark.asyncio
async def test_a_follow_up_question_is_not_titled_again(
    gateway: AsyncClient, answer_engine: ScriptedEngine
) -> None:
    titler = RecordingTitler()
    gateway.app.state.session_titler = titler  # type: ignore[attr-defined]
    notebook_id = await a_notebook(gateway)
    first = (await ask(gateway, notebook_id, "Why is the sky blue?")).json()
    await thread_events(gateway, first["thread_id"])  # reads to `done`

    second = (
        await gateway.post(
            f"/notebooks/{notebook_id}/chat",
            json={"message": "And at sunset?", "session_id": first["session_id"]},
            headers=auth_header(OWNER),
        )
    ).json()
    events = await thread_events(gateway, second["thread_id"])

    assert "title" not in [name for name, _ in events]
    assert titler.questions == ["Why is the sky blue?"]


@pytest.mark.asyncio
async def test_a_session_created_with_a_title_keeps_it(
    gateway: AsyncClient, answer_engine: ScriptedEngine
) -> None:
    titler = RecordingTitler()
    gateway.app.state.session_titler = titler  # type: ignore[attr-defined]
    notebook_id = await a_notebook(gateway)
    created = await gateway.post(
        f"/notebooks/{notebook_id}/chat/sessions",
        json={"title": "Mine"},
        headers=auth_header(OWNER),
    )
    session_id = created.json()["id"]

    body = (
        await gateway.post(
            f"/notebooks/{notebook_id}/chat",
            json={"message": "Why is the sky blue?", "session_id": session_id},
            headers=auth_header(OWNER),
        )
    ).json()
    events = await thread_events(gateway, body["thread_id"])

    assert "title" not in [name for name, _ in events]
    assert titler.questions == []
    assert await session_title(gateway, notebook_id, session_id) == "Mine"


@pytest.mark.asyncio
async def test_a_failing_titler_falls_back_to_the_question(
    gateway: AsyncClient, answer_engine: ScriptedEngine
) -> None:
    gateway.app.state.session_titler = RecordingTitler(error=RuntimeError("down"))  # type: ignore[attr-defined]
    notebook_id = await a_notebook(gateway)
    body = (await ask(gateway, notebook_id, "Why is the sky blue?")).json()

    events = await thread_events(gateway, body["thread_id"])

    assert ("title", {"session_id": body["session_id"], "title": "Why is the sky blue?"}) in events
    assert events[-1][0] == "done"


@pytest.mark.asyncio
async def test_a_hanging_titler_does_not_hold_back_done(
    gateway: AsyncClient, answer_engine: ScriptedEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("services.chat_answers.TITLE_WAIT_SECONDS", 0.05)
    gateway.app.state.session_titler = RecordingTitler(hang=True)  # type: ignore[attr-defined]
    notebook_id = await a_notebook(gateway)
    body = (await ask(gateway, notebook_id, "Why is the sky blue?")).json()

    events = await thread_events(gateway, body["thread_id"])

    assert ("title", {"session_id": body["session_id"], "title": "Why is the sky blue?"}) in events
    assert events[-1][0] == "done"


class BrokenEngine(AnswerEngineProtocol):
    """Fails before its first token, the way a provider outage does."""

    async def answer(self, question: str, **_: object) -> AsyncIterator[EngineEvent]:
        raise RuntimeError("provider down")
        yield  # pragma: no cover - makes this an async generator


@pytest.mark.asyncio
async def test_a_session_whose_first_run_failed_is_titled_by_the_next_answer(
    gateway: AsyncClient, answer_engine: ScriptedEngine
) -> None:
    """The title is written with the answer, so a failed first run writes none; the
    first question that does get answered is the one that names the session."""
    titler = RecordingTitler("Sky colour")
    gateway.app.state.session_titler = titler  # type: ignore[attr-defined]
    gateway.app.state.answer_engine = BrokenEngine()  # type: ignore[attr-defined]
    notebook_id = await a_notebook(gateway)
    first = (await ask(gateway, notebook_id, "Why is the sky blue?")).json()
    assert (await thread_events(gateway, first["thread_id"]))[-1][0] == "error"
    assert await session_title(gateway, notebook_id, first["session_id"]) is None

    gateway.app.state.answer_engine = answer_engine  # type: ignore[attr-defined]
    second = (
        await gateway.post(
            f"/notebooks/{notebook_id}/chat",
            json={"message": "Why is the sky blue, again?", "session_id": first["session_id"]},
            headers=auth_header(OWNER),
        )
    ).json()
    events = await thread_events(gateway, second["thread_id"])

    assert events[-2] == ("title", {"session_id": first["session_id"], "title": "Sky colour"})
    assert await session_title(gateway, notebook_id, first["session_id"]) == "Sky colour"


@pytest.mark.asyncio
async def test_a_cleared_title_stays_cleared_on_the_next_question(
    gateway: AsyncClient, answer_engine: ScriptedEngine
) -> None:
    titler = RecordingTitler()
    gateway.app.state.session_titler = titler  # type: ignore[attr-defined]
    notebook_id = await a_notebook(gateway)
    first = (await ask(gateway, notebook_id, "Why is the sky blue?")).json()
    await thread_events(gateway, first["thread_id"])
    await gateway.patch(
        f"/chat/sessions/{first['session_id']}",
        json={"title": None},
        headers=auth_header(OWNER),
    )

    second = (
        await gateway.post(
            f"/notebooks/{notebook_id}/chat",
            json={"message": "And at sunset?", "session_id": first["session_id"]},
            headers=auth_header(OWNER),
        )
    ).json()
    events = await thread_events(gateway, second["thread_id"])

    assert "title" not in [name for name, _ in events]
    assert await session_title(gateway, notebook_id, first["session_id"]) is None
