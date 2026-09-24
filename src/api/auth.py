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

# auto_error=False so a missing or non-bearer header arrives here as None and gets
# our own code, rather than FastAPI's bare {"detail": "Not authenticated"}.
_bearer = HTTPBearer(auto_error=False, description="Firebase ID token")

# Who every request is when auth.enabled is False. An admin, because a single-user
# local stack with no administrator cannot reach /admin/* to look at itself, and
# this configuration is refused outright in production.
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
    """Verify the token, load or provision the user, reject if disabled.

    Cached on request.state so a route depending on both this and something built
    from it resolves the user once.
    """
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
            # Its own code, not AUTH_INVALID_TOKEN: the client should refresh through
            # the SDK and retry once rather than signing the user out.
            raise ApiError(401, AUTH_TOKEN_EXPIRED, "The token has expired.") from exc
        except IdentityError as exc:
            raise ApiError(401, AUTH_INVALID_TOKEN, "The token could not be verified.") from exc

    user = await _load_or_provision(session, identity, settings)

    if not user.is_active:
        # 403, not 401: the token is fine and refreshing it will not help. This is
        # the local kill switch, and it takes effect on the very next request.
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
    """Write the audit row that pays for admin's reach — or decline to.

    Returns None, and writes nothing, when the admin is acting on their own data: a
    log that records ordinary work stops being read, and a log nobody reads is not a
    control. Flushes but does not commit; the caller's transaction decides.
    """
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
    """Load a notebook and verify the user owns it.

    Raises 404 if the notebook does not exist, 403 if it exists but is not owned by
    the user.
    """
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
    """Audit one notebook deletion — or decline to, when it is the owner's own.

    A named wrapper rather than eight keyword arguments at the call site: the caller
    is a delete handler, and the question it should be answering is "what does
    deleting mean in three stores?", not "which AdminActionTarget goes with which
    AdminActionType?". Wrong pairing there is silent — the row is written, just
    describing the wrong thing.
    """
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
    """The notebooks `user` may see, as a statement for the caller to execute.

    The list-side twin of `owned_notebook`. Ownership has two halves — "may I open
    this one" and "which ones are mine" — and they have to agree: when sharing lands,
    this becomes a join against the membership table on the same day `owned_notebook`
    starts consulting it. Written at the call site instead, the second half is found
    by memory rather than by grep, and the feature ships listing only owned rows.

    Returns a Select rather than rows so paging and execution stay in the repository
    while the decision stays here.
    """
    return select(Notebook).where(Notebook.user_id == user.id)


def visible_sources(user: User) -> Select[tuple[Source]]:
    """The sources `user` may see, as a statement for the caller to execute.

    `Source` carries no owner column of its own (D18) — it is scoped by
    `notebook_id` — so ownership is a join against `Notebook`, kept here rather
    than in `repo.sources` per the no-user_id-comparison-outside-auth rule.
    """
    return select(Source).join(Notebook, Notebook.id == Source.notebook_id).where(
        Notebook.user_id == user.id
    )


def visible_chat_sessions(user: User) -> Select[tuple[ChatSession]]:
    """The chat sessions `user` may see, as a statement for the caller to execute.

    A session inherits ownership from its notebook exactly as a source does (D18),
    so this is the same join, kept here for the same reason: `user_id` is compared
    in one file, and sharing will change this line and `owned_notebook` together.
    """
    return select(ChatSession).join(Notebook, Notebook.id == ChatSession.notebook_id).where(
        Notebook.user_id == user.id
    )


def visible_llm_calls(user: User) -> Select[tuple[LlmCall]]:
    """The ledger rows `user` may read as their own spend: the calls they made.

    By the row's `user_id`, not through its notebook: spend outlives the notebook
    (every ledger key is ON DELETE SET NULL), and an account's bill must still
    count what was spent in a notebook it has since deleted.
    """
    return select(LlmCall).where(LlmCall.user_id == user.id)


def all_llm_calls() -> Select[tuple[LlmCall]]:
    """The whole ledger — what `GET /admin/usage` aggregates.

    Trivial, and here anyway: "whose spend is this" is answered in this file for
    every report, so the unscoped one is a named decision next to the scoped one
    rather than a bare `select(LlmCall)` in a route that reads like a forgotten filter.
    """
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
    """Apply an admin's change to another account's role or status, and audit it.

    The only write to a permission (§6.2). Both refusals guard one failure — an
    administrator locking the system out of itself. The last-admin check cannot fire
    over HTTP today (the caller is itself another active admin), and stays because
    the next caller of this function — a CLI, a bulk import — may not be one.
    It is not race-proof: two admins demoting each other at once both see the
    other still active. Two admins is a small enough team to settle that by talking.

    One audit row per field that actually changes; resending the current value is
    not an action. Flushes but does not commit — the handler's transaction decides.
    """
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


# ── internals ─────────────────────────────────────────────────────────────────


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
    """Insert, and treat a unique violation as "someone else got there first".

    Two concurrent first requests from the same new user must produce one row, not
    an integrity error the second caller sees as a 500.
    """
    session.add(
        User(
            firebase_uid=identity.provider_uid,
            email=identity.email,
            display_name=identity.display_name,
            photo_url=identity.photo_url,
            auth_providers=identity.providers,
            # How the first administrator exists without a seed script. Also admin
            # when auth is switched off entirely: the synthetic LOCAL_IDENTITY is
            # never in bootstrap_admin_emails, and a single-user local stack with no
            # administrator could never reach /admin/* to look at itself.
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
    """Mirror the provider's profile fields. True if anything actually changed —
    an unconditional write would make every request a write."""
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
            # SQLite hands back naive datetimes; Postgres does not.
            last_seen = last_seen.replace(tzinfo=UTC)
        if now - last_seen < timedelta(seconds=throttle_seconds):
            return
    user.last_seen_at = now
    await session.commit()
