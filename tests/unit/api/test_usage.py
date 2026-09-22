# /tests/unit/api/test_usage.py
"""`GET /notebooks/{id}/usage` and `GET /me/usage`: the ledger read back.

Rows are written straight into `llm_calls` with pinned timestamps — what is under
test is the aggregation and who gets to see which rows, not how a chat run records
its calls (that is `test_answer_producer.py`).
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from conftest import auth_header
from httpx import AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from models.chat import ChatSession
from models.llm_call import LlmCall, LlmCallStatus
from models.notebook import Notebook

OWNER = "usage-owner@example.com"
STRANGER = "usage-stranger@example.com"


async def a_user_id(client: AsyncClient, email: str) -> uuid.UUID:
    return uuid.UUID((await client.get("/me", headers=auth_header(email))).json()["id"])


async def a_notebook(client: AsyncClient, name: str, owner: str = OWNER) -> uuid.UUID:
    response = await client.post("/notebooks", json={"name": name}, headers=auth_header(owner))
    return uuid.UUID(response.json()["id"])


def a_call(
    *,
    user_id: uuid.UUID | None,
    notebook_id: uuid.UUID | None,
    session_id: uuid.UUID | None = None,
    operation: str = "generate",
    input_tokens: int = 100,
    output_tokens: int = 10,
    cost: str | None = "0.001000",
    at: datetime = datetime(2026, 9, 1, tzinfo=UTC),
) -> LlmCall:
    return LlmCall(
        user_id=user_id,
        notebook_id=notebook_id,
        session_id=session_id,
        operation=operation,
        provider="openai",
        model="m",
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=Decimal(cost) if cost is not None else None,
        latency_ms=5,
        status=LlmCallStatus.OK,
        created_at=at,
    )


def figures(item: dict) -> tuple:
    return (item["calls"], item["input_tokens"], item["output_tokens"], item["cost_usd"])


@pytest.mark.asyncio
async def test_a_notebook_report_splits_by_step_and_by_chat(
    client: AsyncClient, session: AsyncSession
) -> None:
    owner = await a_user_id(client, OWNER)
    notebook = await a_notebook(client, "Costly")
    elsewhere = await a_notebook(client, "Elsewhere")
    chat = ChatSession(notebook_id=notebook, title="Benchmarks")
    session.add(chat)
    await session.flush()
    session.add_all([
        a_call(user_id=owner, notebook_id=notebook, session_id=chat.id, cost="0.004000"),
        a_call(user_id=owner, notebook_id=notebook, session_id=chat.id, operation="title",
               input_tokens=20, output_tokens=5, cost="0.000100"),
        # A deleted chat's calls: the ledger kept them, the session link is gone.
        a_call(user_id=owner, notebook_id=notebook, session_id=None, cost=None),
        a_call(user_id=owner, notebook_id=elsewhere, session_id=None, cost="9.000000"),
    ])
    await session.commit()

    response = await client.get(f"/notebooks/{notebook}/usage", headers=auth_header(OWNER))

    assert response.status_code == 200
    report = response.json()
    assert report["notebook_id"] == str(notebook)
    # A string, exactly: money is NUMERIC, and a JSON float would round it.
    assert report["totals"] == {
        "calls": 3, "input_tokens": 220, "output_tokens": 25,
        "cost_usd": "0.004100", "unpriced_calls": 1,
    }
    assert [(o["operation"], *figures(o)) for o in report["by_operation"]] == [
        ("generate", 2, 200, 20, "0.004000"),
        ("title", 1, 20, 5, "0.000100"),
    ]
    assert [(s["session_id"], s["title"], *figures(s)) for s in report["by_session"]] == [
        (str(chat.id), "Benchmarks", 2, 120, 15, "0.004100"),
        (None, None, 1, 100, 10, "0.000000"),
    ]
    assert report["by_session"][1]["unpriced_calls"] == 1


@pytest.mark.asyncio
async def test_a_stranger_cannot_read_a_notebook_s_usage(client: AsyncClient) -> None:
    notebook = await a_notebook(client, "Private")

    response = await client.get(f"/notebooks/{notebook}/usage", headers=auth_header(STRANGER))

    assert response.status_code in (403, 404)


@pytest.mark.asyncio
async def test_the_window_bounds_the_report(client: AsyncClient, session: AsyncSession) -> None:
    owner = await a_user_id(client, OWNER)
    notebook = await a_notebook(client, "Windowed")
    session.add_all([
        a_call(user_id=owner, notebook_id=notebook, at=datetime(2026, 8, 31, 23, tzinfo=UTC)),
        a_call(user_id=owner, notebook_id=notebook, at=datetime(2026, 9, 1, 12, tzinfo=UTC)),
        a_call(user_id=owner, notebook_id=notebook, at=datetime(2026, 9, 2, 0, tzinfo=UTC)),
    ])
    await session.commit()

    response = await client.get(
        f"/notebooks/{notebook}/usage",
        params={"since": "2026-09-01T00:00:00Z", "until": "2026-09-02T00:00:00Z"},
        headers=auth_header(OWNER),
    )

    report = response.json()
    assert report["totals"]["calls"] == 1  # since inclusive, until exclusive
    assert report["window"]["since"].startswith("2026-09-01T00:00:00")


@pytest.mark.asyncio
async def test_an_empty_or_backwards_window_is_a_422(client: AsyncClient) -> None:
    notebook = await a_notebook(client, "Backwards")

    response = await client.get(
        f"/notebooks/{notebook}/usage",
        params={"since": "2026-09-02T00:00:00Z", "until": "2026-09-01T00:00:00Z"},
        headers=auth_header(OWNER),
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "USAGE_INVALID_WINDOW"


@pytest.mark.asyncio
async def test_a_notebook_with_no_calls_reports_zeros(client: AsyncClient) -> None:
    notebook = await a_notebook(client, "Quiet")

    report = (await client.get(f"/notebooks/{notebook}/usage", headers=auth_header(OWNER))).json()

    assert report["totals"] == {
        "calls": 0, "input_tokens": 0, "output_tokens": 0,
        "cost_usd": "0.000000", "unpriced_calls": 0,
    }
    assert report["by_operation"] == []
    assert report["by_session"] == []


@pytest.mark.asyncio
async def test_an_account_report_keeps_deleted_notebooks_under_one_null_bucket(
    client: AsyncClient, session: AsyncSession
) -> None:
    owner = await a_user_id(client, OWNER)
    stranger = await a_user_id(client, STRANGER)
    kept = await a_notebook(client, "Kept")
    session.add_all([
        a_call(user_id=owner, notebook_id=kept, cost="0.002000"),
        a_call(user_id=owner, notebook_id=kept, operation="condense_query", cost="0.000500"),
        # Spent in notebooks since deleted: notebook_id was SET NULL.
        a_call(user_id=owner, notebook_id=None, cost="0.001000"),
        a_call(user_id=owner, notebook_id=None, cost="0.001000"),
        # Someone else's spend is not on this bill.
        a_call(user_id=stranger, notebook_id=None, cost="5.000000"),
    ])
    await session.commit()

    response = await client.get("/me/usage", headers=auth_header(OWNER))

    assert response.status_code == 200
    report = response.json()
    assert report["totals"]["calls"] == 4
    assert report["totals"]["cost_usd"] == "0.004500"
    by_notebook = report["by_notebook"]
    assert [(n["notebook_id"], n["name"], n["calls"], n["cost_usd"]) for n in by_notebook] == [
        (str(kept), "Kept", 2, "0.002500"),
        (None, None, 2, "0.002000"),
    ]
    assert {o["operation"]: o["calls"] for o in report["by_operation"]} == {
        "generate": 3, "condense_query": 1,
    }


@pytest.mark.asyncio
async def test_deleting_a_notebook_moves_its_spend_to_the_null_bucket(
    client: AsyncClient, session: AsyncSession
) -> None:
    """Not a hand-written NULL: the foreign key's ON DELETE SET NULL does it. The row
    is deleted directly, since the route's Qdrant/MinIO cleanup is not under test."""
    owner = await a_user_id(client, OWNER)
    doomed = await a_notebook(client, "Doomed")
    session.add(a_call(user_id=owner, notebook_id=doomed, cost="0.003000"))
    await session.commit()

    await session.execute(delete(Notebook).where(Notebook.id == doomed))
    await session.commit()
    report = (await client.get("/me/usage", headers=auth_header(OWNER))).json()

    assert [(n["notebook_id"], n["cost_usd"]) for n in report["by_notebook"]] == [
        (None, "0.003000")
    ]
