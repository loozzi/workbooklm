# /src/api/auth.py

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import Select, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import SessionDep, SettingsDep, VerifierDep
from api.errors import (
    ADMIN_LAST_ACTIVE,
    ADMIN_SELF_MODIFICATION,
    AUTH_ACCOUNT_DISABLED,
    AUTH_FORBIDDEN,
    AUTH_INVALID_TOKEN,
    AUTH_MISSING_TOKEN,
    AUTH_TOKEN_EXPIRED,
    NOTEBOOK_NOT_FOUND,
    ApiError,
)
from config import Settings
from models.admin_action import AdminAction, AdminActionTarget, AdminActionType
from models.chat import ChatSession
from models.llm_call import LlmCall
from models.notebook import Notebook
from models.source import Source
from models.user import User, UserRole
from services.identity import ExpiredTokenError, IdentityError, VerifiedIdentity

_bearer = HTTPBearer(auto_error=False, description="Firebase ID token")

LOCAL_IDENTITY = VerifiedIdentity(
    provider_uid="local:dev",
    email="local@workbooklm.dev",
    display_name="Local Developer",
    providers=["local"],
)


async def current_user(
    request: Request,
    settings: SettingsDep,
    session: SessionDep,
    verifier: VerifierDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)] = None,
) -> User:
    """Verify the token, load or provision the user, reject if disabled."""
    cached = getattr(request.state, "user", None)
    if cached is not None:
        return cached

    if not settings.auth.enabled:
        identity = LOCAL_IDENTITY
    else:
        if credentials is None or not credentials.credentials:
            raise ApiError(401, AUTH_MISSING_TOKEN, "This endpoint requires a bearer token.")
        if verifier is None:  # pragma: no cover — config validation prevents it
            raise ApiError(401, AUTH_INVALID_TOKEN, "No identity verifier is configured.")
        try:
            identity = await verifier.verify(credentials.credentials)
        except ExpiredTokenError as exc:
            raise ApiError(401, AUTH_TOKEN_EXPIRED, "The token has expired.") from exc
        except IdentityError as exc:
            raise ApiError(401, AUTH_INVALID_TOKEN, "The token could not be verified.") from exc

    user = await _load_or_provision(session, identity, settings)

    if not user.is_active:
        raise ApiError(403, AUTH_ACCOUNT_DISABLED, "This account has been disabled.")

    await _touch_last_seen(session, user, settings.auth.last_seen_throttle_seconds)
    request.state.user = user
    return user


CurrentUser = Annotated[User, Depends(current_user)]


async def require_admin(user: CurrentUser) -> User:
    if user.role is not UserRole.ADMIN:
        raise ApiError(403, AUTH_FORBIDDEN, "This endpoint requires an administrator.")
    return user


AdminUser = Annotated[User, Depends(require_admin)]


async def record_admin_action(
    session: AsyncSession,
    settings: Settings,
    *,
    admin: User,
    action: AdminActionType,
    target_type: AdminActionTarget,
    target_id: uuid.UUID,
    target_owner_id: uuid.UUID | None = None,
    detail: dict | None = None,
) -> AdminAction | None:
    """Write the audit row that pays for admin's reach — or decline to."""
    if not settings.auth.admin_audit_enabled:
        return None
    if target_owner_id is not None and target_owner_id == admin.id:
        return None

    row = AdminAction(
        admin_user_id=admin.id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        target_owner_id=target_owner_id,
        detail_json=detail,
    )
    session.add(row)
    await session.flush()
    return row


async def owned_notebook(
    notebook_id: uuid.UUID,
    user: CurrentUser,
    session: SessionDep,
    settings: SettingsDep,
) -> Notebook:
    """Load a notebook and verify the user owns it."""
    notebook = await session.get(Notebook, notebook_id)

    if notebook is not None and (notebook.user_id == user.id):
        return notebook

    if notebook is not None and user.role is UserRole.ADMIN:
        await record_admin_action(
            session,
            settings,
            admin=user,
            action=AdminActionType.READ_NOTEBOOK,
            target_type=AdminActionTarget.NOTEBOOK,
            target_id=notebook.id,
            target_owner_id=notebook.user_id,
            detail={"from": "user", "notebook_name": notebook.name, "to": "admin"},
        )
        await session.commit()
        return notebook

    raise ApiError(404, NOTEBOOK_NOT_FOUND, "The requested notebook could not be found.")


OwnedNotebook = Annotated[Notebook, Depends(owned_notebook)]


async def record_notebook_deletion(
    session: AsyncSession, settings: Settings, *, admin: User, notebook: Notebook
) -> AdminAction | None:
    """Audit one notebook deletion — or decline to, when it is the owner's own."""
    return await record_admin_action(
        session,
        settings,
        admin=admin,
        action=AdminActionType.DELETE_NOTEBOOK,
        target_type=AdminActionTarget.NOTEBOOK,
        target_id=notebook.id,
        target_owner_id=notebook.user_id,
        detail={"notebook_name": notebook.name},
    )


def visible_notebooks(user: User) -> Select[tuple[Notebook]]:
    """The notebooks `user` may see, as a statement for the caller to execute."""
    return select(Notebook).where(Notebook.user_id == user.id)


def visible_sources(user: User) -> Select[tuple[Source]]:
    """The sources `user` may see, as a statement for the caller to execute."""
    return select(Source).join(Notebook, Notebook.id == Source.notebook_id).where(
        Notebook.user_id == user.id
    )


def visible_chat_sessions(user: User) -> Select[tuple[ChatSession]]:
    """The chat sessions `user` may see, as a statement for the caller to execute."""
    return select(ChatSession).join(Notebook, Notebook.id == ChatSession.notebook_id).where(
        Notebook.user_id == user.id
    )


def visible_llm_calls(user: User) -> Select[tuple[LlmCall]]:
    """The ledger rows `user` may read as their own spend: the calls they made."""
    return select(LlmCall).where(LlmCall.user_id == user.id)


def all_llm_calls() -> Select[tuple[LlmCall]]:
    """The whole ledger — what `GET /admin/usage` aggregates."""
    return select(LlmCall)


async def change_user(
    session: AsyncSession,
    settings: Settings,
    *,
    admin: User,
    target: User,
    role: UserRole | None = None,
    is_active: bool | None = None,
) -> None:
    """Apply an admin's change to another account's role or status, and audit it."""
    if target.id == admin.id:
        raise ApiError(
            409, ADMIN_SELF_MODIFICATION, "An administrator cannot change their own role or status."
        )

    demoted = role is not None and role is not UserRole.ADMIN
    if target.role is UserRole.ADMIN and target.is_active and (demoted or is_active is False):
        other_admins = await session.scalar(
            select(func.count())
            .select_from(User)
            .where(User.role == UserRole.ADMIN, User.is_active.is_(True), User.id != target.id)
        )
        if not other_admins:
            raise ApiError(
                409,
                ADMIN_LAST_ACTIVE,
                "The last active administrator cannot be demoted or deactivated.",
            )

    if role is not None and role is not target.role:
        await record_admin_action(
            session,
            settings,
            admin=admin,
            action=AdminActionType.CHANGE_ROLE,
            target_type=AdminActionTarget.USER,
            target_id=target.id,
            target_owner_id=target.id,
            detail={"from": target.role.value, "to": role.value},
        )
        target.role = role

    if is_active is not None and is_active != target.is_active:
        await record_admin_action(
            session,
            settings,
            admin=admin,
            action=(
                AdminActionType.REACTIVATE_USER if is_active else AdminActionType.DEACTIVATE_USER
            ),
            target_type=AdminActionTarget.USER,
            target_id=target.id,
            target_owner_id=target.id,
        )
        target.is_active = is_active

    await session.flush()


async def _select_by_uid(session: AsyncSession, provider_uid: str) -> User | None:
    return await session.scalar(select(User).where(User.firebase_uid == provider_uid))


async def _load_or_provision(
    session: AsyncSession, identity: VerifiedIdentity, settings: Settings
) -> User:
    """There is no registration endpoint — a user comes into existence here."""
    user = await _select_by_uid(session, identity.provider_uid)
    if user is None:
        user = await _provision(session, identity, settings)
    elif _refresh_profile(user, identity):
        await session.commit()
    return user


async def _provision(
    session: AsyncSession, identity: VerifiedIdentity, settings: Settings
) -> User:
    """Insert, and treat a unique violation as "someone else got there first"."""
    session.add(
        User(
            firebase_uid=identity.provider_uid,
            email=identity.email,
            display_name=identity.display_name,
            photo_url=identity.photo_url,
            auth_providers=identity.providers,
            role=(
                UserRole.ADMIN
                if (
                    identity.email in settings.auth.bootstrap_admin_emails
                    or not settings.auth.enabled
                )
                else UserRole.USER
            ),
        )
    )
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()

    user = await _select_by_uid(session, identity.provider_uid)
    if user is None:
        raise ApiError(
            401, AUTH_INVALID_TOKEN, "This identity could not be provisioned."
        )
    return user


def _refresh_profile(user: User, identity: VerifiedIdentity) -> bool:
    """Mirror the provider's profile fields."""
    changed = False
    for field, value in (
        ("display_name", identity.display_name),
        ("photo_url", identity.photo_url),
        ("auth_providers", identity.providers),
    ):
        if value and getattr(user, field) != value:
            setattr(user, field, value)
            changed = True
    return changed


async def _touch_last_seen(session: AsyncSession, user: User, throttle_seconds: int) -> None:
    """Throttled so an SSE chat does not turn every request into a write."""
    now = datetime.now(UTC)
    if user.last_seen_at is not None:
        last_seen = user.last_seen_at
        if last_seen.tzinfo is None:
            last_seen = last_seen.replace(tzinfo=UTC)
        if now - last_seen < timedelta(seconds=throttle_seconds):
            return
    user.last_seen_at = now
    await session.commit()
