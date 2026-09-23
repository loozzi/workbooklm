# /tests/unit/api/test_chat_sessions.py
"""The chat read surface: sessions scoped to a notebook, history that reloads.

The acceptance criterion this file exists for is the last test — an answer written
through the repository comes back over HTTP with its citations, their ordinals and
the source each chunk came from, which is what a page refresh has to rebuild.

There is no write route yet by design: messages are written by the generation path
(POST /chat, SSE), which does not exist. `ChatRepository` is the seam, and the tests
below write through it exactly as that route will.
"""

import uuid

import pytest
from conftest import auth_header
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from models.source import Source, SourceStatus, SourceType
from repo.chat import ChatRepository, CitationDraft

OWNER = "chat-owner@example.com"
STRANGER = "chat-stranger@example.com"


async def a_notebook(client: AsyncClient, email: str = OWNER) -> str:
    response = await client.post(
        "/notebooks", json={"name": "Chatty"}, headers=auth_header(email)
    )
    assert response.status_code == 201
    return response.json()["id"]


async def a_source(session: AsyncSession, notebook_id: str) -> Source:
    source = Source(
        notebook_id=uuid.UUID(notebook_id),
        filename="paper.pdf",
        source_type=SourceType.PDF,
        status=SourceStatus.PROCESSED,
        content_hash=uuid.uuid4().hex * 2,
        file_size_bytes=10,
        storage_key=f"{notebook_id}/{uuid.uuid4()}/paper.pdf",
    )
    session.add(source)
    await session.commit()
    return source


async def an_exchange(session: AsyncSession, notebook_id: str, source: Source) -> str:
    """A question and a cited answer, written the way the SSE route will write them."""
    repo = ChatRepository(session)
    chat = await repo.create_session(uuid.UUID(notebook_id), title="Benchmarks")
    question = await repo.append_question(chat, "What did it score?", parent_answer_id=None)
    await repo.append_answer(
        chat,
        question,
        "It scored 91.2 [1].",
        model_name="claude-sonnet-5",
        citations=[
            CitationDraft(
                ordinal=1,
                claim="The model scored 91.2.",
                confidence=0.87,
                verified=True,
                chunks=[(uuid.uuid4(), source.id)],
            )
        ],
    )
    await session.commit()
    return str(chat.id)


@pytest.mark.asyncio
async def test_a_session_is_created_inside_its_notebook(client: AsyncClient) -> None:
    notebook_id = await a_notebook(client)

    response = await client.post(
        f"/notebooks/{notebook_id}/chat/sessions",
        json={"title": "First question"},
        headers=auth_header(OWNER),
    )

    assert response.status_code == 201
    body = response.json()
    assert body["notebook_id"] == notebook_id
    assert body["title"] == "First question"


@pytest.mark.asyncio
async def test_a_session_may_start_untitled(client: AsyncClient) -> None:
    """The title is written from the first question, which has not been asked yet."""
    notebook_id = await a_notebook(client)

    response = await client.post(
        f"/notebooks/{notebook_id}/chat/sessions", json={}, headers=auth_header(OWNER)
    )

    assert response.status_code == 201
    assert response.json()["title"] is None


@pytest.mark.asyncio
async def test_sessions_are_listed_per_notebook(
    client: AsyncClient, session: AsyncSession
) -> None:
    mine = await a_notebook(client)
    elsewhere = await a_notebook(client)
    await client.post(
        f"/notebooks/{mine}/chat/sessions", json={"title": "mine"}, headers=auth_header(OWNER)
    )
    await client.post(
        f"/notebooks/{elsewhere}/chat/sessions",
        json={"title": "elsewhere"},
        headers=auth_header(OWNER),
    )

    response = await client.get(f"/notebooks/{mine}/chat/sessions", headers=auth_header(OWNER))

    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["title"] == "mine"


@pytest.mark.asyncio
async def test_another_users_notebook_has_no_sessions_to_list(client: AsyncClient) -> None:
    notebook_id = await a_notebook(client)

    response = await client.get(
        f"/notebooks/{notebook_id}/chat/sessions", headers=auth_header(STRANGER)
    )

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_history_reloads_with_its_citations_intact(
    client: AsyncClient, session: AsyncSession
) -> None:
    """The acceptance criterion, over HTTP: refresh the page, get the sources back."""
    notebook_id = await a_notebook(client)
    source = await a_source(session, notebook_id)
    chat_id = await an_exchange(session, notebook_id, source)

    response = await client.get(
        f"/chat/sessions/{chat_id}/messages", headers=auth_header(OWNER)
    )

    assert response.status_code == 200
    messages = response.json()["items"]
    assert [message["role"] for message in messages] == ["user", "assistant"]
    answer = messages[1]
    assert answer["model_name"] == "claude-sonnet-5"
    citation = answer["citations"][0]
    assert citation["ordinal"] == 1
    assert citation["claim"] == "The model scored 91.2."
    assert citation["verified"] is True
    assert citation["chunks"][0]["source_id"] == str(source.id)


@pytest.mark.asyncio
async def test_a_question_comes_back_without_citations(
    client: AsyncClient, session: AsyncSession
) -> None:
    notebook_id = await a_notebook(client)
    source = await a_source(session, notebook_id)
    chat_id = await an_exchange(session, notebook_id, source)

    messages = (
        await client.get(f"/chat/sessions/{chat_id}/messages", headers=auth_header(OWNER))
    ).json()["items"]

    assert messages[0]["citations"] == []
    assert messages[0]["model_name"] is None


@pytest.mark.asyncio
async def test_another_users_history_is_a_404(
    client: AsyncClient, session: AsyncSession
) -> None:
    notebook_id = await a_notebook(client)
    source = await a_source(session, notebook_id)
    chat_id = await an_exchange(session, notebook_id, source)

    response = await client.get(
        f"/chat/sessions/{chat_id}/messages", headers=auth_header(STRANGER)
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CHAT_SESSION_NOT_FOUND"


@pytest.mark.asyncio
async def test_renaming_a_session(client: AsyncClient) -> None:
    notebook_id = await a_notebook(client)
    created = await client.post(
        f"/notebooks/{notebook_id}/chat/sessions", json={}, headers=auth_header(OWNER)
    )
    chat_id = created.json()["id"]

    response = await client.patch(
        f"/chat/sessions/{chat_id}", json={"title": "Named later"}, headers=auth_header(OWNER)
    )

    assert response.status_code == 200
    assert response.json()["title"] == "Named later"


@pytest.mark.asyncio
async def test_deleting_a_session_takes_its_history(
    client: AsyncClient, session: AsyncSession
) -> None:
    notebook_id = await a_notebook(client)
    source = await a_source(session, notebook_id)
    chat_id = await an_exchange(session, notebook_id, source)

    response = await client.delete(f"/chat/sessions/{chat_id}", headers=auth_header(OWNER))

    assert response.status_code == 204
    gone = await client.get(
        f"/chat/sessions/{chat_id}/messages", headers=auth_header(OWNER)
    )
    assert gone.status_code == 404


@pytest.mark.asyncio
async def test_most_cited_sources_is_served_per_notebook(
    client: AsyncClient, session: AsyncSession
) -> None:
    """The payoff of storing citations as rows: cited-ness is an endpoint, not a scan."""
    notebook_id = await a_notebook(client)
    source = await a_source(session, notebook_id)
    await an_exchange(session, notebook_id, source)

    response = await client.get(
        f"/notebooks/{notebook_id}/chat/cited-sources", headers=auth_header(OWNER)
    )

    assert response.status_code == 200
    assert response.json()["items"] == [{"source_id": str(source.id), "times_cited": 1}]


@pytest.mark.asyncio
async def test_most_cited_sources_is_paged_with_a_real_total(
    client: AsyncClient, session: AsyncSession
) -> None:
    """`total` is every cited source, not the length of this page, so `has_next` works."""
    notebook_id = await a_notebook(client)
    for _ in range(3):
        await an_exchange(session, notebook_id, await a_source(session, notebook_id))

    first = await client.get(
        f"/notebooks/{notebook_id}/chat/cited-sources?page=1&page_size=2",
        headers=auth_header(OWNER),
    )
    last = await client.get(
        f"/notebooks/{notebook_id}/chat/cited-sources?page=2&page_size=2",
        headers=auth_header(OWNER),
    )

    assert (first.json()["total"], len(first.json()["items"]), first.json()["has_next"]) == (
        3, 2, True,
    )
    assert (last.json()["page"], len(last.json()["items"]), last.json()["has_next"]) == (
        2, 1, False,
    )
    seen = {i["source_id"] for i in first.json()["items"] + last.json()["items"]}
    assert len(seen) == 3
