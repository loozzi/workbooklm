# /tests/unit/api/test_auth_dependencies.py
"""The whole enforcement surface: two dependencies and one audit helper.

Every case here is reachable over HTTP against an in-memory database with the dev
verifier — no Firebase project, no Docker.
"""

import pytest
from conftest import BOOTSTRAP_ADMIN_EMAIL, auth_header
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import record_admin_action
from config import AuthSettings, Settings
from models.admin_action import AdminAction, AdminActionTarget, AdminActionType
from models.user import User, UserRole

# ── 401 ───────────────────────────────────────────────────────────────────────


async def test_no_authorization_header_is_401_missing_token(client: AsyncClient) -> None:
    response = await client.get("/me")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "AUTH_MISSING_TOKEN"


async def test_a_malformed_header_is_also_missing_not_invalid(client: AsyncClient) -> None:
    """"Basic abc" carries no bearer token at all — telling the client its token is
    invalid would send it to sign out when it never presented one."""
    response = await client.get("/me", headers={"Authorization": "Basic abc"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "AUTH_MISSING_TOKEN"


async def test_an_unverifiable_token_is_401_invalid(client: AsyncClient) -> None:
    response = await client.get("/me", headers={"Authorization": "Bearer nonsense"})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "AUTH_INVALID_TOKEN"


async def test_an_expired_token_has_its_own_code(client: AsyncClient) -> None:
    """The acceptance criterion for the refresh path: a client that cannot tell
    expiry from invalidity signs its users out once an hour."""
    response = await client.get(
        "/me", headers={"Authorization": "Bearer dev-expired:someone@example.com"}
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "AUTH_TOKEN_EXPIRED"


# ── just-in-time provisioning ─────────────────────────────────────────────────


async def test_the_first_valid_token_creates_the_user(
    client: AsyncClient, session: AsyncSession
) -> None:
    """There is no registration endpoint. This is how a user comes to exist."""
    response = await client.get("/me", headers=auth_header("new@example.com"))
    assert response.status_code == 200

    user = await session.scalar(select(User).where(User.email == "new@example.com"))
    assert user is not None
    assert user.role is UserRole.USER
    assert user.is_active is True
    assert user.auth_providers == ["dev"]


async def test_a_second_request_reuses_the_same_user(
    client: AsyncClient, session: AsyncSession
) -> None:
    first = await client.get("/me", headers=auth_header("repeat@example.com"))
    second = await client.get("/me", headers=auth_header("repeat@example.com"))
    assert first.json()["id"] == second.json()["id"]
    assert len((await session.scalars(select(User))).all()) == 1


async def test_a_bootstrap_email_is_provisioned_as_admin(client: AsyncClient) -> None:
    """How the first administrator exists without a seed script or a manual UPDATE."""
    response = await client.get("/me", headers=auth_header(BOOTSTRAP_ADMIN_EMAIL))
    assert response.json()["role"] == "admin"


async def test_the_bootstrap_match_ignores_case(client: AsyncClient) -> None:
    response = await client.get("/me", headers=auth_header(BOOTSTRAP_ADMIN_EMAIL.upper()))
    assert response.json()["role"] == "admin"


async def test_a_changed_display_name_is_refreshed_on_sign_in(
    client: AsyncClient, session: AsyncSession
) -> None:
    await client.get("/me", headers=auth_header("shifting@example.com"))
    user = await session.scalar(select(User).where(User.email == "shifting@example.com"))
    assert user is not None
    user.display_name = "Stale"
    await session.commit()

    response = await client.get("/me", headers=auth_header("shifting@example.com"))
    assert response.json()["display_name"] == "Shifting"


# ── 403 ───────────────────────────────────────────────────────────────────────


async def test_a_disabled_account_is_403_not_401(
    client: AsyncClient, session: AsyncSession
) -> None:
    """This is the project's own revocation switch, and it is immediate — it does
    not wait for a Firebase token to expire. 403 not 401 because the token is fine;
    retrying or refreshing it will not help."""
    await client.get("/me", headers=auth_header("banned@example.com"))
    user = await session.scalar(select(User).where(User.email == "banned@example.com"))
    assert user is not None
    user.is_active = False
    await session.commit()

    response = await client.get("/me", headers=auth_header("banned@example.com"))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "AUTH_ACCOUNT_DISABLED"


async def test_require_admin_rejects_a_plain_user() -> None:
    """require_admin tested directly: the routes it guards land in Task 7, and the
    rule it enforces should not wait on them."""
    from api.auth import require_admin
    from api.errors import ApiError

    plain = User(firebase_uid="uid-plain", email="plain@example.com", role=UserRole.USER)
    with pytest.raises(ApiError) as raised:
        await require_admin(plain)
    assert raised.value.status_code == 403
    assert raised.value.code == "AUTH_FORBIDDEN"


async def test_require_admin_lets_an_admin_through() -> None:
    from api.auth import require_admin

    boss = User(firebase_uid="uid-boss", email=BOOTSTRAP_ADMIN_EMAIL, role=UserRole.ADMIN)
    assert await require_admin(boss) is boss


# ── last_seen throttling ──────────────────────────────────────────────────────


async def test_last_seen_is_stamped_on_first_sight(
    client: AsyncClient, session: AsyncSession
) -> None:
    await client.get("/me", headers=auth_header("seen@example.com"))
    user = await session.scalar(select(User).where(User.email == "seen@example.com"))
    assert user is not None and user.last_seen_at is not None


async def test_last_seen_is_not_rewritten_on_every_request(
    client: AsyncClient, session: AsyncSession
) -> None:
    """A long SSE chat must not become a database write per request."""
    await client.get("/me", headers=auth_header("chatty@example.com"))
    user = await session.scalar(select(User).where(User.email == "chatty@example.com"))
    assert user is not None
    first = user.last_seen_at

    await client.get("/me", headers=auth_header("chatty@example.com"))
    await session.refresh(user)
    assert user.last_seen_at == first


# ── auth switched off ─────────────────────────────────────────────────────────


async def test_disabled_auth_serves_a_synthetic_local_admin(session: AsyncSession) -> None:
    """`docker compose up` must yield a working system with no Firebase project —
    including /admin/*, which a single-user local stack could otherwise never reach."""
    from httpx import ASGITransport
    from httpx import AsyncClient as Client

    from api.app import create_app
    from api.dependencies import get_session

    settings = Settings(
        _env_file=None, environment="dev", auth=AuthSettings(enabled=False)
    )
    app = create_app(settings)

    async def _session_override():
        yield session

    app.dependency_overrides[get_session] = _session_override
    async with Client(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/me")

    assert response.status_code == 200
    assert response.json()["role"] == "admin"


# ── the audit helper ──────────────────────────────────────────────────────────


async def _user(session: AsyncSession, email: str, role: UserRole = UserRole.USER) -> User:
    user = User(firebase_uid=f"uid-{email}", email=email, role=role)
    session.add(user)
    await session.commit()
    return user


async def test_reaching_another_users_data_writes_an_audit_row(
    session: AsyncSession, settings: Settings
) -> None:
    admin = await _user(session, "admin@example.com", UserRole.ADMIN)
    owner = await _user(session, "owner@example.com")

    row = await record_admin_action(
        session,
        settings,
        admin=admin,
        action=AdminActionType.READ_NOTEBOOK,
        target_type=AdminActionTarget.NOTEBOOK,
        target_id=owner.id,
        target_owner_id=owner.id,
    )
    await session.commit()

    assert row is not None
    stored = await session.scalar(select(AdminAction))
    assert stored is not None and stored.admin_user_id == admin.id


async def test_an_admin_acting_on_their_own_data_writes_nothing(
    session: AsyncSession, settings: Settings
) -> None:
    """An audit log that records ordinary work stops being read, and a log nobody
    reads is not a control."""
    admin = await _user(session, "admin@example.com", UserRole.ADMIN)

    row = await record_admin_action(
        session,
        settings,
        admin=admin,
        action=AdminActionType.READ_NOTEBOOK,
        target_type=AdminActionTarget.NOTEBOOK,
        target_id=admin.id,
        target_owner_id=admin.id,
    )
    await session.commit()

    assert row is None
    assert await session.scalar(select(AdminAction)) is None


async def test_auditing_can_be_switched_off_for_local_development(
    session: AsyncSession,
) -> None:
    quiet = Settings(
        _env_file=None,
        environment="test",
        auth=AuthSettings(provider="dev", admin_audit_enabled=False),
    )
    admin = await _user(session, "admin@example.com", UserRole.ADMIN)
    owner = await _user(session, "owner@example.com")

    row = await record_admin_action(
        session,
        quiet,
        admin=admin,
        action=AdminActionType.READ_NOTEBOOK,
        target_type=AdminActionTarget.NOTEBOOK,
        target_id=owner.id,
        target_owner_id=owner.id,
    )
    assert row is None
