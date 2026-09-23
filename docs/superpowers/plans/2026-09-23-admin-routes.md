# Admin routes + identity switch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship the five `/admin/*` routes from architecture.md §6.1–6.2 and a web admin area
reached through a User ⇄ Admin identity switch in the header.

**Architecture:** Permission decisions (self-modification, last-admin lockout, the unscoped
ledger scope) live in `api/auth.py`; cross-account reads live in a new `repo/admin.py`;
`api/routes/admin.py` is thin and every handler takes `AdminUser`. The web switch swaps
the stored bearer token between two editable `dev:` presets; the Admin link is shown from
`/me`'s `role`, not from the switch position.

**Tech Stack:** FastAPI, SQLAlchemy 2 async, Pydantic v2, pytest (SQLite in-memory);
Next.js 16 App Router, React 19, Tailwind 4.

Spec: `docs/superpowers/specs/2026-09-23-admin-routes-design.md`.

## Global Constraints

- No `user.role` / `user_id` comparison used as a permission check outside `src/api/auth.py`
  (CLAUDE.md rule 6). Join conditions that only attach labels (an email) are allowed in
  `repo/admin.py` and say so in its docstring.
- Every route declares `AdminUser` (rule 7). Errors are `ApiError`, never `HTTPException`.
- `cost_usd` serializes as a string decimal (Pydantic `Decimal`).
- Every file starts with `# /path/from/repo/root` comment (Python). Line length 100.
- Single test file: `cd src && uv run pytest -c pyproject.toml ../tests/unit/api/test_admin.py -v`.
- Web: `cd web && npm run lint && npx tsc --noEmit`.
- Preset tokens: `dev:user@local.dev`, `dev:admin@local.dev`.

---

### Task 1: Permission helpers in `api/auth.py`

**Files:**
- Modify: `src/api/auth.py` (imports; new `change_user`, `all_llm_calls` next to `visible_llm_calls`)
- Test: `tests/unit/api/test_admin.py` (created here)

**Interfaces:**
- Produces:
  - `async def change_user(session: AsyncSession, settings: Settings, *, admin: User, target: User, role: UserRole | None = None, is_active: bool | None = None) -> None` — raises `ApiError(409, ADMIN_SELF_MODIFICATION)` / `ApiError(409, ADMIN_LAST_ACTIVE)`; writes one `admin_actions` row per field that actually changes; assigns the fields; flushes, does not commit.
  - `def all_llm_calls() -> Select[tuple[LlmCall]]`

- [ ] **Step 1: Failing tests** — `test_admin.py` with direct-call tests on `change_user`:
  self-change → 409 `ADMIN_SELF_MODIFICATION`; demoting the only active admin (caller is a
  transient admin object not in the DB — the case is unreachable over HTTP since the caller
  is always another active admin, so it is tested at the function) → 409
  `ADMIN_LAST_ACTIVE`; role change writes `change_role` with `{"from","to"}`; deactivate /
  reactivate write their actions; an unchanged value writes nothing.
- [ ] **Step 2:** run, expect ImportError.
- [ ] **Step 3: Implement**

```python
async def change_user(session, settings, *, admin, target, role=None, is_active=None) -> None:
    if target.id == admin.id:
        raise ApiError(409, ADMIN_SELF_MODIFICATION, "An administrator cannot change their own role or status.")
    demoted = role is not None and role is not UserRole.ADMIN
    if target.role is UserRole.ADMIN and target.is_active and (demoted or is_active is False):
        others = await session.scalar(
            select(func.count()).select_from(User).where(
                User.role == UserRole.ADMIN, User.is_active.is_(True), User.id != target.id))
        if not others:
            raise ApiError(409, ADMIN_LAST_ACTIVE, "The last active administrator cannot be demoted or deactivated.")
    if role is not None and role is not target.role:
        await record_admin_action(session, settings, admin=admin, action=AdminActionType.CHANGE_ROLE,
            target_type=AdminActionTarget.USER, target_id=target.id, target_owner_id=target.id,
            detail={"from": target.role.value, "to": role.value})
        target.role = role
    if is_active is not None and is_active != target.is_active:
        await record_admin_action(session, settings, admin=admin,
            action=AdminActionType.REACTIVATE_USER if is_active else AdminActionType.DEACTIVATE_USER,
            target_type=AdminActionTarget.USER, target_id=target.id, target_owner_id=target.id)
        target.is_active = is_active
    await session.flush()

def all_llm_calls() -> Select[tuple[LlmCall]]:
    return select(LlmCall)
```

- [ ] **Step 4:** run, expect PASS. **Step 5:** commit `feat(auth): guard and audit admin changes to a user`.

### Task 2: Ledger groups and cross-account reads

**Files:**
- Modify: `src/repo/llm_calls.py` — public `quantize_cost(value) -> Decimal` (used by `_totals`), `LlmUsageReader.by_user()`, `.by_model()`
- Create: `src/repo/admin.py`

**Interfaces:**
- Produces (`repo/admin.py`):
  - `UserOverview(user: User, notebook_count: int, cost_usd: Decimal)`
  - `NotebookOverview(notebook: Notebook, owner_email: str, source_count: int)`
  - `AuditEntry(action: AdminAction, admin_email: str, target_owner_email: str | None)`
  - `AuditFilter(admin_user_id, target_type, target_id, since, until)` — all optional
  - `AdminReader(db_session)` with `users(only: uuid.UUID | None = None) -> list[UserOverview]`,
    `notebooks() -> list[NotebookOverview]`, `audit(flt: AuditFilter, *, limit: int) -> tuple[int, list[AuditEntry]]`
  - `LlmUsageReader.by_user()` → groups keyed by `user_id`, label email; `by_model()` keyed by model.

Queries: user notebook counts and spend are GROUP BY subqueries outer-joined to `users`,
ordered `created_at, id`; notebooks join `users` for the owner's email and outer-join a
source-count subquery, ordered `updated_at DESC, id DESC`; audit joins two `aliased(User)`
(actor inner, target owner outer), filters by the `AuditFilter` fields, counts with the same
conditions, orders `created_at DESC, id DESC`, applies `limit`.

- [ ] Covered by the route tests of Task 3 (these are queries with no logic of their own).
- [ ] Commit together with Task 3.

### Task 3: `api/routes/admin.py` + tests

**Files:**
- Create: `src/api/routes/admin.py`
- Modify: `src/api/app.py` (import + `include_router(admin.router)`)
- Modify: `src/api/routes/usage.py` — rename `_aware` → `aware`, `_window` → `usage_window` so admin reuses them
- Test: `tests/unit/api/test_admin.py`

**Interfaces:**
- Consumes: Task 1 `change_user`, `all_llm_calls`; Task 2 `AdminReader`, `by_user`, `by_model`.
- Produces HTTP:
  - `GET /admin/users` → `AdminUserResponse[]` `{id,email,display_name,role,is_active,created_at,last_seen_at,notebook_count,cost_usd}`
  - `PATCH /admin/users/{id}` body `{role?, is_active?}` (`extra=forbid`, at least one → else 422) → `AdminUserResponse`; 404 `USER_NOT_FOUND`
  - `GET /admin/notebooks` → `{id,name,description,created_at,updated_at,owner:{id,email},source_count}[]`
  - `GET /admin/usage?group_by=user|model|operation&since&until` → `{window,group_by,totals,groups:[{key,label,...figures}]}`; default window start = earliest `users.created_at`
  - `GET /admin/audit?admin_user_id&target_type&target_id&since&until&limit(1..500, default 50)` → `{total, actions:[{id,admin:{id,email},action,target_type,target_id,target_owner:{id,email}|null,detail,created_at}]}`

Tests (HTTP, `auth_header`, `BOOTSTRAP_ADMIN_EMAIL` is the admin):
- every route → 403 `AUTH_FORBIDDEN` for a plain user
- users list: counts + cost string; PATCH role writes `change_role`; PATCH deactivate → target's next request 403 `AUTH_ACCOUNT_DISABLED`; PATCH self → 409; `{}` → 422; unknown id → 404
- notebooks: sees another user's notebook with owner email and source count 0
- usage: `group_by=user` has the `null` group; `model`; `operation`; groups sum to totals
- audit: rows from PATCH appear newest first; `target_type` filter; `limit=1` keeps `total`

- [ ] Write tests → fail → implement → pass → `make lint` → commit `feat(admin): add /admin users, notebooks, usage and audit routes`.

### Task 4: Web identity switch

**Files:**
- Modify: `web/lib/token-store.tsx` — `presets: Record<Identity, string>`, `setPreset(id, v)`, `identity: Identity | null` (which preset equals the token)
- Create: `web/lib/use-me.ts` — `useMe()` = `useApi<Me>("/me")`
- Modify: `web/lib/types.ts` — `Me`, `AdminUser`, `AdminNotebook`, `AdminUsageReport`, `AdminAction`, `AuditLog`
- Modify: `web/components/app-header.tsx` — `IdentitySwitch` (User | Admin segmented), `AdminLink` when `me.role === "admin"`, preset inputs in `AuthMenu`

- [ ] Implement, `npm run lint`, `npx tsc --noEmit`, commit `feat(web): switch between user and admin dev identities`.

### Task 5: Web `/admin` pages

**Files:**
- Create: `web/app/admin/layout.tsx` (tab nav), `web/app/admin/page.tsx` (redirect to `/admin/users`),
  `web/app/admin/users/page.tsx`, `web/app/admin/notebooks/page.tsx`, `web/app/admin/usage/page.tsx`,
  `web/app/admin/audit/page.tsx`, `web/components/admin-error.tsx` (403 hint)

- Users: role `<select>` and active toggle → PATCH, row-level error, own row disabled (match `me.id`).
- Notebooks: table, name links to `/notebooks/{id}`.
- Usage: `group_by` picker + `RangePicker`, reuses `TotalsCards` / `UsageTable`.
- Audit: table, `target_type` filter, "Load more" raises `limit` by 50.

- [ ] Implement, lint, typecheck, commit `feat(web): add admin pages`.

### Task 6: Docs and config

- `src/.env.example` AUTH block: how to enable the switch.
- `web/README.md`: identity switch section.
- `docs/architecture.md`: §6.2 `/admin/usage` example with nested `totals`; changelog line.
- CLAUDE.md: mention `/admin/*` exists.
- [ ] Commit `docs: admin routes and identity switch`.
