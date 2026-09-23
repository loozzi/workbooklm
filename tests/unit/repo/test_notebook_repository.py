# /tests/unit/repo/test_notebook_repository.py
"""NotebookRepository.list_page: the home page's order is the last chat, not the last edit.

Timestamps are written explicitly rather than left to `now()`: SQLite's clock has
one-second resolution, so rows created in one test would all tie and the order under
test would be decided by the id tiebreak instead.
"""

import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.chat import ChatSession
from models.notebook import Notebook
from models.user import User
from repo.notebooks import NotebookRepository

T0 = datetime(2026, 1, 1, 12, 0, 0)


def at(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


@pytest.fixture
async def user(session: AsyncSession) -> User:
    user = User(email=f"{uuid.uuid4().hex}@example.com", firebase_uid=uuid.uuid4().hex)
    session.add(user)
    await session.flush()
    return user


async def a_notebook(
    session: AsyncSession, user: User, name: str, *, created: int, updated: int
) -> Notebook:
    notebook = Notebook(
        user_id=user.id, name=name, created_at=at(created), updated_at=at(updated)
    )
    session.add(notebook)
    await session.flush()
    return notebook


async def a_chat(session: AsyncSession, notebook: Notebook, *, active: int) -> None:
    session.add(ChatSession(notebook_id=notebook.id, created_at=at(0), updated_at=at(active)))
    await session.flush()


async def listed(session: AsyncSession, user: User) -> list[tuple[str, datetime]]:
    rows = await NotebookRepository(session).list_page(
        select(Notebook).where(Notebook.user_id == user.id), limit=10, offset=0
    )
    return [(notebook.name, active) for notebook, active in rows]


@pytest.mark.asyncio
async def test_a_notebook_chatted_in_recently_outranks_one_edited_recently(
    session: AsyncSession, user: User
) -> None:
    edited = await a_notebook(session, user, "edited", created=0, updated=100)
    chatted = await a_notebook(session, user, "chatted", created=0, updated=0)
    await a_chat(session, edited, active=10)
    await a_chat(session, chatted, active=50)

    assert [name for name, _ in await listed(session, user)] == ["chatted", "edited"]


@pytest.mark.asyncio
async def test_the_newest_of_several_sessions_is_what_counts(
    session: AsyncSession, user: User
) -> None:
    busy = await a_notebook(session, user, "busy", created=0, updated=0)
    other = await a_notebook(session, user, "other", created=0, updated=0)
    await a_chat(session, busy, active=5)
    await a_chat(session, busy, active=80)
    await a_chat(session, other, active=40)

    rows = await listed(session, user)

    assert [name for name, _ in rows] == ["busy", "other"]
    assert rows[0][1] == at(80)


@pytest.mark.asyncio
async def test_a_notebook_without_chats_ranks_by_when_it_was_created(
    session: AsyncSession, user: User
) -> None:
    """Created, not updated: renaming a notebook nobody has asked in is not using it."""
    await a_notebook(session, user, "new", created=60, updated=60)
    await a_notebook(session, user, "renamed", created=0, updated=90)
    chatted = await a_notebook(session, user, "chatted", created=0, updated=0)
    await a_chat(session, chatted, active=30)

    rows = await listed(session, user)

    assert [name for name, _ in rows] == ["new", "chatted", "renamed"]
    assert rows[2][1] == at(0)
