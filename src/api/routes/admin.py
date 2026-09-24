# /src/api/routes/admin.py
"""`/admin/*` — every account, notebook, dollar and audit row, for an administrator
(§6.1–6.2, D19).

Every handler takes `AdminUser`; the one write (`PATCH /admin/users/{id}`) hands its
decision to `api.auth.change_user`, so the rules about who may change whom stay in the
file that holds the rest of the permission surface. The reads here write no audit
row: listing metadata is what the admin area is for, and D19's trail is for reaching
into another account's *content*, which `owned_notebook` already records.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Query, status
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import func, select

from api.auth import AdminUser, all_llm_calls, change_user
from api.dependencies import SessionDep, SettingsDep
from api.errors import USER_NOT_FOUND, ApiError, ErrorResponse
from api.routes.usage import (
    SinceQuery,
    UntilQuery,
    UsageFigures,
    UsageWindow,
    aware,
    usage_window,
)
from models.admin_action import AdminActionTarget, AdminActionType
from models.user import User, UserRole
from repo.admin import AdminReader, AuditFilter, UserOverview
from repo.llm_calls import LlmUsageReader

router = APIRouter(prefix="/admin", tags=["admin"])

_FORBIDDEN = {
    status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
    status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
}


class UserRef(BaseModel):
    id: uuid.UUID
    email: str


class AdminUserResponse(BaseModel):
    """An account as the admin area lists it. Named `…Response` so it does not shadow
    `api.auth.AdminUser`, the dependency every handler here takes."""

    id: uuid.UUID
    email: str
    display_name: str | None
    role: UserRole
    is_active: bool
    created_at: datetime
    last_seen_at: datetime | None
    notebook_count: int
    cost_usd: Decimal

    @classmethod
    def of(cls, overview: UserOverview) -> "AdminUserResponse":
        user = overview.user
        return cls(
            id=user.id,
            email=user.email,
            display_name=user.display_name,
            role=user.role,
            is_active=user.is_active,
            created_at=user.created_at,
            last_seen_at=user.last_seen_at,
            notebook_count=overview.notebook_count,
            cost_usd=overview.cost_usd,
        )


class UserChange(BaseModel):
    """Both optional, at least one required. `extra="forbid"` so a typo such as
    `{"active": false}` is a 422, not a silent no-op that reads as success."""

    model_config = ConfigDict(extra="forbid")

    role: UserRole | None = None
    is_active: bool | None = None

    @model_validator(mode="after")
    def _something_to_change(self) -> "UserChange":
        if self.role is None and self.is_active is None:
            raise ValueError("Send `role`, `is_active`, or both.")
        return self


class AdminNotebook(BaseModel):
    id: uuid.UUID
    name: str
    description: str | None
    created_at: datetime
    updated_at: datetime
    owner: UserRef
    source_count: int


class AdminUsageGroup(UsageFigures):
    """`key` is a user id, a model or an operation; `null` under `group_by=user` is
    spend by a deleted account or by no account at all (eval, CLI)."""

    key: str | None
    label: str | None


class AdminUsageReport(BaseModel):
    window: UsageWindow
    group_by: Literal["user", "model", "operation"]
    totals: UsageFigures
    groups: list[AdminUsageGroup]


class AdminActionResponse(BaseModel):
    id: uuid.UUID
    admin: UserRef
    action: AdminActionType
    target_type: AdminActionTarget
    target_id: uuid.UUID
    target_owner: UserRef | None
    detail: dict | None
    created_at: datetime


class AuditLog(BaseModel):
    total: int
    actions: list[AdminActionResponse]


@router.get("/users", response_model=list[AdminUserResponse], responses=_FORBIDDEN)
async def list_users(_: AdminUser, session: SessionDep) -> list[AdminUserResponse]:
    """Every account, oldest first, with its notebook count and all-time spend."""
    return [AdminUserResponse.of(o) for o in await AdminReader(session).users()]


@router.patch(
    "/users/{user_id}",
    response_model=AdminUserResponse,
    responses={
        **_FORBIDDEN,
        status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
        status.HTTP_409_CONFLICT: {"model": ErrorResponse},
    },
)
async def update_user(
    user_id: uuid.UUID,
    change: UserChange,
    admin: AdminUser,
    session: SessionDep,
    settings: SettingsDep,
) -> AdminUserResponse:
    """Set another account's role and/or status. A deactivation takes effect on the
    target's very next request — no waiting for their token to expire (§5.6)."""
    target = await session.get(User, user_id)
    if target is None:
        raise ApiError(status.HTTP_404_NOT_FOUND, USER_NOT_FOUND, "No such user.")
    await change_user(
        session, settings, admin=admin, target=target, role=change.role, is_active=change.is_active
    )
    await session.commit()
    [overview] = await AdminReader(session).users(only=target.id)
    return AdminUserResponse.of(overview)


@router.get("/notebooks", response_model=list[AdminNotebook], responses=_FORBIDDEN)
async def list_notebooks(_: AdminUser, session: SessionDep) -> list[AdminNotebook]:
    """Every notebook, whoever owns it, most recently changed first."""
    return [
        AdminNotebook(
            id=o.notebook.id,
            name=o.notebook.name,
            description=o.notebook.description,
            created_at=o.notebook.created_at,
            updated_at=o.notebook.updated_at,
            owner=UserRef(id=o.notebook.user_id, email=o.owner_email),
            source_count=o.source_count,
        )
        for o in await AdminReader(session).notebooks()
    ]


@router.get(
    "/usage",
    response_model=AdminUsageReport,
    responses={**_FORBIDDEN, status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse}},
)
async def system_usage(
    _: AdminUser,
    session: SessionDep,
    group_by: Literal["user", "model", "operation"] = "user",
    since: SinceQuery = None,
    until: UntilQuery = None,
) -> AdminUsageReport:
    """The whole ledger, by account, model or pipeline step.

    An omitted `since` is labelled with the first account's creation — the start of
    the system as far as the ledger can tell. The ledger's own first row would do
    too, but an empty ledger has none, and the window would collapse to a point.
    """
    start = await session.scalar(select(func.min(User.created_at)))
    window = usage_window(since, until, start)
    reader = LlmUsageReader(session, all_llm_calls(), since=aware(since), until=aware(until))
    groups = await {
        "user": reader.by_user,
        "model": reader.by_model,
        "operation": reader.by_operation,
    }[group_by]()
    return AdminUsageReport(
        window=window,
        group_by=group_by,
        totals=UsageFigures.of(await reader.totals()),
        groups=[
            AdminUsageGroup.of(
                g.totals, key=None if g.key is None else str(g.key), label=g.label
            )
            for g in groups
        ],
    )


@router.get(
    "/audit",
    response_model=AuditLog,
    responses={**_FORBIDDEN, status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse}},
)
async def audit_log(
    _: AdminUser,
    session: SessionDep,
    admin_user_id: uuid.UUID | None = None,
    target_type: AdminActionTarget | None = None,
    target_id: uuid.UUID | None = None,
    since: SinceQuery = None,
    until: UntilQuery = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> AuditLog:
    """The `admin_actions` trail, newest first. Read-only by design: no route deletes
    a row, and the acting admin's account cannot be deleted out from under it."""
    total, entries = await AdminReader(session).audit(
        AuditFilter(
            admin_user_id=admin_user_id,
            target_type=target_type,
            target_id=target_id,
            since=aware(since),
            until=aware(until),
        ),
        limit=limit,
    )
    return AuditLog(
        total=total,
        actions=[
            AdminActionResponse(
                id=e.action.id,
                admin=UserRef(id=e.action.admin_user_id, email=e.admin_email),
                action=e.action.action,
                target_type=e.action.target_type,
                target_id=e.action.target_id,
                target_owner=(
                    UserRef(id=e.action.target_owner_id, email=e.target_owner_email)
                    if e.action.target_owner_id is not None and e.target_owner_email is not None
                    else None
                ),
                detail=e.action.detail_json,
                created_at=e.action.created_at,
            )
            for e in entries
        ],
    )
