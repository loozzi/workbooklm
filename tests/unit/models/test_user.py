# /tests/unit/models/test_user.py
"""The two tables identity adds, and the constraints that make them trustworthy."""

import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from models.admin_action import AdminAction, AdminActionTarget, AdminActionType
from models.user import User, UserRole


async def _make_user(session: AsyncSession, email: str, **overrides: object) -> User:
    user = User(firebase_uid=f"uid-{email}", email=email, **overrides)
    session.add(user)
    await session.commit()
    return user


async def test_a_new_user_defaults_to_the_user_role_and_is_active(session: AsyncSession) -> None:
    user = await _make_user(session, "someone@example.com")
    assert user.role is UserRole.USER
    assert user.is_active is True
    assert user.auth_providers == []
    assert user.last_seen_at is None
    assert user.created_at is not None


async def test_firebase_uid_is_unique(session: AsyncSession) -> None:
    """The per-request lookup. A duplicate would make "who is this" ambiguous."""
    session.add(User(firebase_uid="same", email="a@example.com"))
    session.add(User(firebase_uid="same", email="b@example.com"))
    with pytest.raises(IntegrityError):
        await session.commit()


async def test_email_is_unique(session: AsyncSession) -> None:
    session.add(User(firebase_uid="one", email="same@example.com"))
    session.add(User(firebase_uid="two", email="same@example.com"))
    with pytest.raises(IntegrityError):
        await session.commit()


async def test_role_round_trips_as_its_value_not_its_python_name(session: AsyncSession) -> None:
    """The column is ENUM('user','admin'). If SQLAlchemy stored member names the
    database would hold 'ADMIN' and every hand-written query would miss.

    The ORM read alone does not pin this: SQLAlchemy's Enum type round-trips by
    name-or-value, so `stored is UserRole.ADMIN` would hold even if the row on disk
    held 'ADMIN'. Only a raw read of what the database actually stored proves it.
    """
    await _make_user(session, "boss@example.com", role=UserRole.ADMIN)

    stored = await session.scalar(select(User.role).where(User.email == "boss@example.com"))
    assert stored is UserRole.ADMIN
    assert UserRole.ADMIN.value == "admin"

    raw = await session.scalar(
        text("SELECT role FROM users WHERE email = :email"), {"email": "boss@example.com"}
    )
    assert raw == "admin"


async def test_auth_providers_round_trips_as_a_list(session: AsyncSession) -> None:
    user = await _make_user(
        session, "linked@example.com", auth_providers=["github.com", "google.com"]
    )
    session.expunge_all()
    reloaded = await session.get(User, user.id)
    assert reloaded is not None
    assert reloaded.auth_providers == ["github.com", "google.com"]


async def test_an_admin_action_records_who_touched_whose_data(session: AsyncSession) -> None:
    admin = await _make_user(session, "admin@example.com", role=UserRole.ADMIN)
    owner = await _make_user(session, "owner@example.com")
    target = uuid.uuid4()

    session.add(
        AdminAction(
            admin_user_id=admin.id,
            action=AdminActionType.CHANGE_ROLE,
            target_type=AdminActionTarget.USER,
            target_id=target,
            target_owner_id=owner.id,
            detail_json={"from": "user", "to": "admin"},
        )
    )
    await session.commit()

    row = await session.scalar(select(AdminAction))
    assert row is not None
    assert row.admin_user_id == admin.id
    assert row.action is AdminActionType.CHANGE_ROLE
    assert row.target_id == target
    assert row.detail_json == {"from": "user", "to": "admin"}


def test_target_id_is_not_a_foreign_key() -> None:
    """The most important row in an audit log is often the one describing something
    that no longer exists. A dangling target_id must be storable.

    A runtime write-and-read does not prove this: SQLite does not enforce foreign
    keys unless a connection turns PRAGMA foreign_keys on, so a write would succeed
    identically whether or not target_id were declared as a ForeignKey. The mapper
    metadata is what actually says whether the constraint exists.
    """
    columns_with_fks = {fk.parent.name for fk in AdminAction.__table__.foreign_keys}
    assert "target_id" not in columns_with_fks
    assert "admin_user_id" in columns_with_fks
    assert "target_owner_id" in columns_with_fks
