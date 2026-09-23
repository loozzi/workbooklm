# /tests/unit/api/test_chat_edit.py
# Fixtures are imported from test_chat_retry and requested by name, which ruff reads
# as each test redefining an import.
# ruff: noqa: F811
"""Editing a question, and switching between its edits (D41).

What an edit has to get right, over HTTP:

1. It adds a question beside the old one instead of rewriting it, and the old
   question's answers and follow-ups come back when switched to.
2. The model is given the history up to the edited question's parent — nothing of
   the question being replaced or of what was said after it.
3. It does not rename the session (D37), not even when the first question is edited.

Variants are compared by id, not by position: the suite's SQLite clock has
one-second resolution, so two questions asked within one second tie on `created_at`
and their order falls to the id tiebreak. Postgres timestamps do not tie like that.
"""

import pytest
from chat_rig import engine  # noqa: F401 - `engine` is a fixture
from conftest import auth_header
from httpx import AsyncClient
from test_chat_retry import (  # noqa: F401 - fixtures are used by name
    OWNER,
    STRANGER,
    _settle,
    a_notebook,
    answer_engine,
    ask,
    gateway,
    said,
    transcript,
)


async def edit(client: AsyncClient, message_id: str, message: str, *, email: str = OWNER):
    return await client.post(
        f"/chat/messages/{message_id}/edit", json={"message": message}, headers=auth_header(email)
    )


async def edit_and_wait(client: AsyncClient, message_id: str, message: str) -> None:
    response = await edit(client, message_id, message)
    assert response.status_code == 202
    await _settle(client, response.json()["thread_id"])


async def switch_question(client: AsyncClient, session_id: str, message_id: str):
    return await client.patch(
        f"/chat/sessions/{session_id}/active-question",
        json={"message_id": message_id},
        headers=auth_header(OWNER),
    )


async def test_an_edit_branches_beside_the_question_and_switching_back_restores_it(gateway):
    notebook_id = await a_notebook(gateway)
    session_id = (await ask(gateway, notebook_id, "Q1"))["session_id"]
    await ask(gateway, notebook_id, "Q2", session_id)
    original = (await transcript(gateway, session_id))[0]

    await edit_and_wait(gateway, original["id"], "Q1 edited")

    rows = await transcript(gateway, session_id)
    # Q2 was asked after the old Q1, so it is not on the edit's branch.
    assert said(rows) == [("user", "Q1 edited"), ("assistant", "answer 3")]
    edited = rows[0]
    assert {v["id"] for v in edited["variants"]} == {original["id"], edited["id"]}
    assert edited["variant_index"] in (1, 2)

    response = await switch_question(gateway, session_id, original["id"])
    assert response.status_code == 200
    assert [row["content"] for row in await transcript(gateway, session_id)] == [
        "Q1", "answer 1", "Q2", "answer 2",
    ]

    await switch_question(gateway, session_id, edited["id"])
    assert said(await transcript(gateway, session_id)) == [
        ("user", "Q1 edited"),
        ("assistant", "answer 3"),
    ]


async def test_an_edit_is_given_the_history_before_it_and_nothing_after(gateway, answer_engine):
    notebook_id = await a_notebook(gateway)
    session_id = (await ask(gateway, notebook_id, "Q1"))["session_id"]
    await ask(gateway, notebook_id, "Q2", session_id)
    await ask(gateway, notebook_id, "Q3", session_id)
    rows = await transcript(gateway, session_id)

    answer_engine.histories.clear()
    await edit_and_wait(gateway, rows[2]["id"], "Q2 edited")

    assert answer_engine.histories[-1] == [("user", "Q1"), ("assistant", "answer 1")]
    assert said(await transcript(gateway, session_id)) == [
        ("user", "Q1"),
        ("assistant", "answer 1"),
        ("user", "Q2 edited"),
        ("assistant", "answer 4"),
    ]


async def test_a_question_that_was_never_edited_offers_no_switcher(gateway):
    notebook_id = await a_notebook(gateway)
    session_id = (await ask(gateway, notebook_id, "Q1"))["session_id"]

    question = (await transcript(gateway, session_id))[0]

    assert [v["id"] for v in question["variants"]] == [question["id"]]
    assert question["variant_index"] == 1


async def test_editing_the_first_question_does_not_rename_the_session(gateway):
    notebook_id = await a_notebook(gateway)
    session_id = (await ask(gateway, notebook_id, "Q1"))["session_id"]
    sessions = await gateway.get(
        f"/notebooks/{notebook_id}/chat/sessions", headers=auth_header(OWNER)
    )
    before = sessions.json()["items"][0]["title"]

    rows = await transcript(gateway, session_id)
    await edit_and_wait(gateway, rows[0]["id"], "Something else entirely")

    sessions = await gateway.get(
        f"/notebooks/{notebook_id}/chat/sessions", headers=auth_header(OWNER)
    )
    assert sessions.json()["items"][0]["title"] == before


async def test_an_empty_edit_is_refused(gateway):
    notebook_id = await a_notebook(gateway)
    session_id = (await ask(gateway, notebook_id, "Q1"))["session_id"]
    rows = await transcript(gateway, session_id)

    response = await edit(gateway, rows[0]["id"], "")

    assert response.status_code == 422


async def test_another_users_question_cannot_be_edited_or_switched_to(gateway):
    notebook_id = await a_notebook(gateway)
    session_id = (await ask(gateway, notebook_id, "Q1"))["session_id"]
    question_id = (await transcript(gateway, session_id))[0]["id"]

    # Ownership is asked of the session, as for a retry, so the code names the session.
    response = await edit(gateway, question_id, "mine now", email=STRANGER)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CHAT_SESSION_NOT_FOUND"

    # The session is the owner's, but the question named is from another session.
    other_session = (await ask(gateway, notebook_id, "elsewhere"))["session_id"]
    other_question = (await transcript(gateway, other_session))[0]["id"]
    response = await switch_question(gateway, session_id, other_question)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "CHAT_MESSAGE_NOT_FOUND"


@pytest.mark.parametrize("edits", [1, 2])
async def test_every_edit_is_offered(gateway, edits):
    notebook_id = await a_notebook(gateway)
    session_id = (await ask(gateway, notebook_id, "Q1"))["session_id"]
    first = (await transcript(gateway, session_id))[0]["id"]

    for n in range(edits):
        await edit_and_wait(gateway, first, f"edit {n}")

    question = (await transcript(gateway, session_id))[0]
    assert len(question["variants"]) == edits + 1
    assert sorted(v["variant_index"] for v in question["variants"]) == list(
        range(1, edits + 2)
    )
