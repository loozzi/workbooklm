# /tests/unit/api/test_admin.py
"""`/admin/*` and `change_user`: the cross-account view and the one permission write.

The HTTP cases run with the dev verifier; `BOOTSTRAP_ADMIN_EMAIL` becomes an admin on
its first request. The last-admin lockout is tested on `change_user` directly — over
HTTP the caller is always another active admin, so that 409 cannot be reached there,
and it exists for the caller that comes later.
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from conftest import BOOTSTRAP_ADMIN_EMAIL, auth_header
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import change_user
from api.errors import ApiError
from config import Settings
from models.admin_action import AdminAction, AdminActionTarget, AdminActionType
from models.llm_call import LlmCall, LlmCallStatus
from models.user import User, UserRole

ADMIN = BOOTSTRAP_ADMIN_EMAIL
ALICE = "alice@example.com"
BOB = "bob@example.com"


async def a_user_id(client: AsyncClient, email: str) -> uuid.UUID:
    return uuid.UUID((await client.get("/me", headers=auth_header(email))).json()["id"])


async def a_notebook(client: AsyncClient, owner: str, name: str = "Notes") -> uuid.UUID:
    response = await client.post("/notebooks", json={"name": name}, headers=auth_header(owner))
    return uuid.UUID(response.json()["id"])


def a_call(
    *,
    user_id: uuid.UUID | None,
    model: str = "m",
    operation: str = "generate",
    cost: str | None = "0.001000",
    at: datetime = datetime(2026, 9, 1, tzinfo=UTC),
) -> LlmCall:
    return LlmCall(
        user_id=user_id,
        notebook_id=None,
        operation=operation,
        provider="openai",
        model=model,
        input_tokens=100,
        output_tokens=10,
        cost_usd=Decimal(cost) if cost is not None else None,
        latency_ms=5,
        status=LlmCallStatus.OK,
        created_at=at,
    )


async def audit_rows(session: AsyncSession) -> list[AdminAction]:
    return list((await session.scalars(select(AdminAction))).all())


# ── who may call ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/admin/users"),
        ("PATCH", f"/admin/users/{uuid.uuid4()}"),
        ("GET", "/admin/notebooks"),
        ("GET", "/admin/usage"),
        ("GET", "/admin/audit"),
    ],
)
async def test_a_plain_user_is_forbidden_everywhere(
    client: AsyncClient, method: str, path: str
) -> None:
    response = await client.request(
        method, path, json={"role": "admin"}, headers=auth_header(ALICE)
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "AUTH_FORBIDDEN"


# ── change_user, directly ─────────────────────────────────────────────────────


async def test_change_user_refuses_the_admin_s_own_account(
    client: AsyncClient, session: AsyncSession, settings: Settings
) -> None:
    admin = await session.get(User, await a_user_id(client, ADMIN))

    with pytest.raises(ApiError) as exc:
        await change_user(session, settings, admin=admin, target=admin, role=UserRole.USER)

    assert exc.value.code == "ADMIN_SELF_MODIFICATION"


@pytest.mark.parametrize("change", [{"role": UserRole.USER}, {"is_active": False}])
async def test_change_user_refuses_to_remove_the_last_active_admin(
    client: AsyncClient, session: AsyncSession, settings: Settings, change: dict
) -> None:
    only_admin = await session.get(User, await a_user_id(client, ADMIN))
    # A caller that is not in the table: over HTTP the caller is itself an active
    # admin, which is exactly why the lockout cannot be reached that way.
    outsider = User(id=uuid.uuid4(), firebase_uid="x", email="x@example.com", role=UserRole.ADMIN)

    with pytest.raises(ApiError) as exc:
        await change_user(session, settings, admin=outsider, target=only_admin, **change)

    assert exc.value.code == "ADMIN_LAST_ACTIVE"
    assert only_admin.role is UserRole.ADMIN and only_admin.is_active


async def test_change_user_writes_nothing_for_a_value_that_does_not_change(
    client: AsyncClient, session: AsyncSession, settings: Settings
) -> None:
    admin = await session.get(User, await a_user_id(client, ADMIN))
    alice = await session.get(User, await a_user_id(client, ALICE))

    await change_user(session, settings, admin=admin, target=alice, role=UserRole.USER,
                      is_active=True)

    assert await audit_rows(session) == []


# ── /admin/users ──────────────────────────────────────────────────────────────


async def test_the_user_list_carries_notebook_counts_and_spend(
    client: AsyncClient, session: AsyncSession
) -> None:
    await a_user_id(client, ADMIN)
    alice = await a_user_id(client, ALICE)
    await a_notebook(client, ALICE, "One")
    await a_notebook(client, ALICE, "Two")
    session.add_all([
        a_call(user_id=alice, cost="0.002000"),
        a_call(user_id=alice, cost=None),
    ])
    await session.commit()

    response = await client.get("/admin/users", headers=auth_header(ADMIN))

    assert response.status_code == 200
    by_email = {u["email"]: u for u in response.json()}
    assert by_email[ALICE]["notebook_count"] == 2
    assert by_email[ALICE]["cost_usd"] == "0.002000"
    assert by_email[ALICE]["role"] == "user"
    assert by_email[ADMIN]["role"] == "admin"
    assert by_email[ADMIN]["notebook_count"] == 0
    assert by_email[ADMIN]["cost_usd"] == "0.000000"


async def test_promoting_a_user_is_audited_with_from_and_to(
    client: AsyncClient, session: AsyncSession
) -> None:
    admin = await a_user_id(client, ADMIN)
    alice = await a_user_id(client, ALICE)

    response = await client.patch(
        f"/admin/users/{alice}", json={"role": "admin"}, headers=auth_header(ADMIN)
    )

    assert response.status_code == 200
    assert response.json()["role"] == "admin"
    [row] = await audit_rows(session)
    assert row.action is AdminActionType.CHANGE_ROLE
    assert row.target_type is AdminActionTarget.USER
    assert (row.admin_user_id, row.target_id, row.target_owner_id) == (admin, alice, alice)
    assert row.detail_json == {"from": "user", "to": "admin"}


async def test_a_deactivated_user_is_locked_out_on_the_next_request(
    client: AsyncClient, session: AsyncSession
) -> None:
    await a_user_id(client, ADMIN)
    alice = await a_user_id(client, ALICE)

    response = await client.patch(
        f"/admin/users/{alice}", json={"is_active": False}, headers=auth_header(ADMIN)
    )
    assert response.status_code == 200
    assert response.json()["is_active"] is False

    locked = await client.get("/me", headers=auth_header(ALICE))
    assert locked.status_code == 403
    assert locked.json()["error"]["code"] == "AUTH_ACCOUNT_DISABLED"

    await client.patch(
        f"/admin/users/{alice}", json={"is_active": True}, headers=auth_header(ADMIN)
    )
    assert (await client.get("/me", headers=auth_header(ALICE))).status_code == 200
    actions = sorted(r.action.value for r in await audit_rows(session))
    assert actions == ["deactivate_user", "reactivate_user"]


async def test_an_admin_cannot_patch_their_own_account(client: AsyncClient) -> None:
    admin = await a_user_id(client, ADMIN)

    response = await client.patch(
        f"/admin/users/{admin}", json={"is_active": False}, headers=auth_header(ADMIN)
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ADMIN_SELF_MODIFICATION"


async def test_an_empty_patch_is_422(client: AsyncClient) -> None:
    await a_user_id(client, ADMIN)
    alice = await a_user_id(client, ALICE)

    response = await client.patch(f"/admin/users/{alice}", json={}, headers=auth_header(ADMIN))

    assert response.status_code == 422


async def test_patching_an_unknown_user_is_404(client: AsyncClient) -> None:
    response = await client.patch(
        f"/admin/users/{uuid.uuid4()}", json={"role": "admin"}, headers=auth_header(ADMIN)
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "USER_NOT_FOUND"


# ── /admin/notebooks ──────────────────────────────────────────────────────────


async def test_the_notebook_list_spans_every_owner(client: AsyncClient) -> None:
    alice = await a_user_id(client, ALICE)
    notebook = await a_notebook(client, ALICE, "Alice's")
    await a_notebook(client, BOB, "Bob's")

    response = await client.get("/admin/notebooks", headers=auth_header(ADMIN))

    assert response.status_code == 200
    items = {n["name"]: n for n in response.json()}
    assert set(items) == {"Alice's", "Bob's"}
    assert items["Alice's"]["id"] == str(notebook)
    assert items["Alice's"]["owner"] == {"id": str(alice), "email": ALICE}
    assert items["Alice's"]["source_count"] == 0


# ── /admin/usage ──────────────────────────────────────────────────────────────


async def test_usage_groups_by_user_and_keeps_the_ownerless_bucket(
    client: AsyncClient, session: AsyncSession
) -> None:
    await a_user_id(client, ADMIN)
    alice = await a_user_id(client, ALICE)
    session.add_all([
        a_call(user_id=alice, cost="0.003000"),
        # An eval or CLI call, or a deleted account: no user, still spend.
        a_call(user_id=None, cost="0.001000"),
    ])
    await session.commit()

    response = await client.get("/admin/usage?group_by=user", headers=auth_header(ADMIN))

    assert response.status_code == 200
    report = response.json()
    assert report["group_by"] == "user"
    assert report["totals"]["calls"] == 2
    assert report["totals"]["cost_usd"] == "0.004000"
    assert [(g["key"], g["label"], g["cost_usd"]) for g in report["groups"]] == [
        (str(alice), ALICE, "0.003000"),
        (None, None, "0.001000"),
    ]


@pytest.mark.parametrize(
    ("group_by", "keys"),
    [("model", {"small", "large"}), ("operation", {"generate", "embed_query"})],
)
async def test_usage_groups_by_model_and_operation(
    client: AsyncClient, session: AsyncSession, group_by: str, keys: set[str]
) -> None:
    alice = await a_user_id(client, ALICE)
    session.add_all([
        a_call(user_id=alice, model="small", operation="generate"),
        a_call(user_id=alice, model="large", operation="embed_query"),
        a_call(user_id=alice, model="large", operation="embed_query"),
    ])
    await session.commit()

    response = await client.get(f"/admin/usage?group_by={group_by}", headers=auth_header(ADMIN))

    report = response.json()
    assert {g["key"] for g in report["groups"]} == keys
    assert sum(g["calls"] for g in report["groups"]) == report["totals"]["calls"] == 3


async def test_usage_rejects_an_inverted_window(client: AsyncClient) -> None:
    response = await client.get(
        "/admin/usage?since=2026-09-02T00:00:00Z&until=2026-09-01T00:00:00Z",
        headers=auth_header(ADMIN),
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "USAGE_INVALID_WINDOW"


# ── /admin/audit ──────────────────────────────────────────────────────────────


async def test_the_audit_log_reads_newest_first_and_filters(
    client: AsyncClient, session: AsyncSession
) -> None:
    admin = await a_user_id(client, ADMIN)
    alice = await a_user_id(client, ALICE)
    notebook = await a_notebook(client, ALICE)
    session.add_all([
        AdminAction(
            admin_user_id=admin, action=AdminActionType.READ_NOTEBOOK,
            target_type=AdminActionTarget.NOTEBOOK, target_id=notebook,
            target_owner_id=alice, created_at=datetime(2026, 9, 1, tzinfo=UTC),
        ),
        AdminAction(
            admin_user_id=admin, action=AdminActionType.CHANGE_ROLE,
            target_type=AdminActionTarget.USER, target_id=alice, target_owner_id=alice,
            detail_json={"from": "user", "to": "admin"},
            created_at=datetime(2026, 9, 2, tzinfo=UTC),
        ),
    ])
    await session.commit()

    everything = (await client.get("/admin/audit", headers=auth_header(ADMIN))).json()
    assert everything["total"] == 2
    first = everything["actions"][0]
    assert first["action"] == "change_role"
    assert first["admin"] == {"id": str(admin), "email": ADMIN}
    assert first["target_owner"] == {"id": str(alice), "email": ALICE}
    assert first["detail"] == {"from": "user", "to": "admin"}

    notebooks_only = (
        await client.get("/admin/audit?target_type=notebook", headers=auth_header(ADMIN))
    ).json()
    assert [a["action"] for a in notebooks_only["actions"]] == ["read_notebook"]

    by_target = (
        await client.get(f"/admin/audit?target_id={alice}", headers=auth_header(ADMIN))
    ).json()
    assert [a["action"] for a in by_target["actions"]] == ["change_role"]

    early = (
        await client.get("/admin/audit?until=2026-09-01T12:00:00Z", headers=auth_header(ADMIN))
    ).json()
    assert [a["action"] for a in early["actions"]] == ["read_notebook"]

    # `limit` trims the page, never the total it describes.
    page = (await client.get("/admin/audit?limit=1", headers=auth_header(ADMIN))).json()
    assert page["total"] == 2
    assert len(page["actions"]) == 1


async def test_the_audit_limit_is_capped(client: AsyncClient) -> None:
    response = await client.get("/admin/audit?limit=501", headers=auth_header(ADMIN))
    assert response.status_code == 422
