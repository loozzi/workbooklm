# /tests/unit/api/test_chat_suggestions.py
"""`POST /chat/answers/{id}/suggestions`: follow-ups on request, off the answer's thread.

Generated from the saved answer and the passages its retrieval kept, stored on the
answer, and read back after that — so a reload costs no model call. A failure stores
nothing and returns no chips, and the next request tries again.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest
from chat_rig import engine, open_gateway  # noqa: F401 - `engine` is a fixture
from conftest import auth_header
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from api.dependencies import get_vector_store
from config import Settings
from rag.schemas import Chunk, TokenEvent

OWNER = "chips-owner@example.com"
STRANGER = "chips-stranger@example.com"
CHUNK = Chunk(
    source_id=uuid.uuid4(), source_type="text", chunk_index=0, text="RRF fuses.", section_path=[]
)


class SnapshotEngine:
    """Answers with one token and leaves the retrieval snapshot on the run."""

    async def answer(self, question: str, **options: object) -> AsyncIterator[TokenEvent]:
        options["run"].retrieved_chunks = [{"chunk_id": str(CHUNK.point_id)}]
        yield TokenEvent(text="An answer.")

    async def title(self, question: str, **_: object) -> str:
        return "Titled"


class FakeSuggester:
    def __init__(self, *outcomes: list[str] | Exception) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[dict] = []

    async def suggest_followups(self, question, answer, passages, *, notebook_id=None, usage=None):
        self.calls.append({"question": question, "answer": answer, "passages": list(passages)})
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeVectorStore:
    def __init__(self) -> None:
        self.asked: list[tuple[object, list[uuid.UUID]]] = []

    async def get_chunks(self, notebook_id, chunk_ids):
        self.asked.append((notebook_id, list(chunk_ids)))
        return [CHUNK]


@pytest.fixture
async def gateway(
    settings: Settings,
    engine: AsyncEngine,  # noqa: F811 - overrides the in-memory engine, see test_chat_retry
    session: AsyncSession,
) -> AsyncIterator[AsyncClient]:
    async for client in open_gateway(settings, engine, session, SnapshotEngine()):
        yield client


@pytest.fixture
def store(gateway: AsyncClient) -> FakeVectorStore:
    fake = FakeVectorStore()
    gateway.app.dependency_overrides[get_vector_store] = lambda: fake  # type: ignore[attr-defined]
    return fake


def use_suggester(client: AsyncClient, suggester: FakeSuggester | None) -> None:
    client.app.state.question_suggester = suggester  # type: ignore[attr-defined]


async def an_answer(client: AsyncClient) -> tuple[str, str]:
    """Ask once and wait for the run; return the notebook id and the answer id."""
    notebook = await client.post("/notebooks", json={"name": "N"}, headers=auth_header(OWNER))
    notebook_id = notebook.json()["id"]
    asked = await client.post(
        f"/notebooks/{notebook_id}/chat", json={"message": "why?"}, headers=auth_header(OWNER)
    )
    runner = client.app.state.chat_runner  # type: ignore[attr-defined]
    await runner.wait_for(uuid.UUID(asked.json()["thread_id"]))
    rows = await client.get(
        f"/chat/sessions/{asked.json()['session_id']}/messages", headers=auth_header(OWNER)
    )
    return notebook_id, rows.json()[-1]["id"]


async def suggestions(client: AsyncClient, answer_id: str, email: str = OWNER):
    return await client.post(f"/chat/answers/{answer_id}/suggestions", headers=auth_header(email))


async def test_the_first_request_generates_and_later_ones_read_back(gateway, store):
    suggester = FakeSuggester(["And then?", " ", "Why not?"])
    use_suggester(gateway, suggester)
    notebook_id, answer_id = await an_answer(gateway)

    first = await suggestions(gateway, answer_id)
    second = await suggestions(gateway, answer_id)

    assert first.status_code == 200
    assert first.json() == {"answer_id": answer_id, "questions": ["And then?", "Why not?"]}
    assert second.json() == first.json()
    assert suggester.calls == [
        {"question": "why?", "answer": "An answer.", "passages": ["RRF fuses."]}
    ]
    # The passages are read inside the answer's notebook, by the ids retrieval kept.
    assert store.asked == [(uuid.UUID(notebook_id), [CHUNK.point_id])]


async def test_the_run_never_waits_on_a_suggester(gateway, store):
    """The thread ends at `done` with no chips: they are asked for separately."""
    suggester = FakeSuggester(["Next?"])
    use_suggester(gateway, suggester)
    await an_answer(gateway)

    assert suggester.calls == []


async def test_a_failure_returns_no_chips_and_the_next_request_tries_again(gateway, store):
    use_suggester(gateway, FakeSuggester(RuntimeError("provider down"), ["Next?"]))
    _, answer_id = await an_answer(gateway)

    assert (await suggestions(gateway, answer_id)).json()["questions"] == []
    assert (await suggestions(gateway, answer_id)).json()["questions"] == ["Next?"]


async def test_a_slow_suggester_is_given_up_on(gateway, store, monkeypatch):
    import services.suggestions

    monkeypatch.setattr(services.suggestions, "FOLLOWUPS_WAIT_SECONDS", 0.01)

    class Slow(FakeSuggester):
        async def suggest_followups(self, *args, **kwargs):
            await asyncio.sleep(1)
            return ["late"]

    use_suggester(gateway, Slow())
    _, answer_id = await an_answer(gateway)

    assert (await suggestions(gateway, answer_id)).json()["questions"] == []


async def test_without_a_model_there_are_no_chips(gateway, store):
    use_suggester(gateway, None)
    _, answer_id = await an_answer(gateway)

    response = await suggestions(gateway, answer_id)
    assert response.status_code == 200
    assert response.json()["questions"] == []


async def test_another_users_answer_is_not_found(gateway, store):
    use_suggester(gateway, FakeSuggester(["Next?"]))
    _, answer_id = await an_answer(gateway)

    for target in (answer_id, str(uuid.uuid4())):
        response = await suggestions(gateway, target, email=STRANGER)
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "CHAT_ANSWER_NOT_FOUND"
