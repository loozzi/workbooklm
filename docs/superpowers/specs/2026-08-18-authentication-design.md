# WorkbookLM — Authentication & Authorization Design

> **Date:** 2026-08-18
> **Author:** Nguyen Quang Thao
> **Status:** Approved design — not yet implemented
> **Affects:** `architecture.md` §2/§3/§4/§5/§6/§7/§8/§11, `high-level-architecture.md` §4/§5/§8/§9, `software-architecture.md` §2/§3/§4/§7/§9/§10, `design.md` §2/§3/§5/§8, `proposal.md` §5/§10, `README.md`

---

## 1. Problem

Every document in the set currently asserts some version of *"there is no external auth provider; user identity is simplified."* Notebooks have no owner, so the only isolation the system provides is that you must know a UUID to reach a notebook. That is adequate for a single-user demo and inadequate for anything else, and it makes two questions unanswerable: *whose* notebook is this, and *who* is allowed to act on it.

This design adds identity and permission without touching the retrieval engine.

## 2. Shape of the solution

**Identity is delegated. Permission is not.**

Firebase Authentication handles the social sign-in flow in the browser. WorkbookLM never sees a password, never implements an OAuth redirect, never stores a refresh token, and has no login endpoint. It receives a signed assertion of *who the caller is* and decides for itself *what that caller may do*.

```
Browser                          API                        PostgreSQL
   │                              │                             │
   │ signInWithPopup(Google)      │                             │
   ├──────────► Firebase          │                             │
   │ ◄────────── ID token (RS256, ≤1h)                          │
   │                              │                             │
   │ Authorization: Bearer <tok>  │                             │
   ├─────────────────────────────►│                             │
   │                              │ verify signature vs cached  │
   │                              │ JWKS — no network call      │
   │                              │                             │
   │                              │ SELECT role, is_active      │
   │                              ├────────────────────────────►│
   │                              │ ◄───────────────────────────┤
   │                              │                             │
   │                              │ role + ownership decide     │
   │ ◄─────────────────────────────┤ 200 / 401 / 403 / 404      │
```

The split is the whole design: **Firebase is the authority on identity, PostgreSQL is the authority on permission.**

## 3. Decisions

### 3.1 Firebase Authentication, not a hand-rolled identity system

Social login is a solved problem with a long tail of correctness details — provider quirks, account linking, email verification, token rotation, revocation. Implementing it is a portfolio liability, not an asset: it demonstrates willingness to rebuild commodity infrastructure. Firebase's free tier covers this project's entire scope, its client SDKs handle the redirect and popup flows, and the server-side integration is one function call against a public key set.

*Alternatives:* Auth0 (equivalent, lower free tier), Supabase Auth (would pull in a second Postgres), Authlib + per-provider OAuth (weeks of work, all of it undifferentiated).

### 3.2 Role lives in PostgreSQL, not in Firebase custom claims

`users.role` is authoritative. The ID token is read for identity only.

Custom claims would remove one indexed primary-key lookup from the hot path, and cost more than they save. A claim is baked into a token that lives up to an hour, so a demotion does not take effect until the client refreshes — a revoked admin stays an admin for up to 60 minutes. Writing a claim also requires a Firebase Admin SDK call in the middle of an admin action, which turns a local transaction into a distributed one.

The DB lookup buys back more than it costs: the same query returns `is_active`, which is checked on every request. That is the project's own revocation switch, and it is immediate — it does not wait for a token to expire.

### 3.3 Ownership is enforced once, at the notebook boundary

`notebooks.user_id` is the only ownership column in the system.

Every other store is already keyed by `notebook_id`: sources, ingestion jobs, chat sessions, `llm_calls`, the Qdrant collection `notebook_{id}`, the storage prefix `{notebook_id}/…`, and every Phase 8 graph node. Establishing that the caller owns a notebook therefore secures the entire subtree beneath it, and nothing downstream needs a second check.

This is a property the existing architecture handed us for free, and it is worth naming: per-notebook isolation was chosen for deletion simplicity and data isolation (D7, D13), and it turns out to be exactly the shape multi-tenancy needs. `src/rag/` requires no change of any kind.

### 3.4 A non-owned resource returns 404, not 403

`403` on someone else's notebook confirms it exists. The API returns `404` for any resource the caller cannot reach, so a UUID probe cannot distinguish "no such notebook" from "not yours." `403` is reserved for cases where the caller is already known to be inside the resource's blast radius: a disabled account, or a non-admin calling an admin route.

### 3.5 Admin is a superuser, and every cross-user action is logged

`admin` passes every ownership check. There is no partial-access tier.

The honest reason is that a metadata-only admin cannot do the job — diagnosing a user's failed ingestion means reading their source, and an admin who can delete a notebook can already destroy its contents. Pretending otherwise would put a boundary in the docs that the first support request would break.

The cost of that reach is a mandatory audit trail. Every admin action against a resource they do not own writes an `admin_actions` row: who, what, which resource, whose it was, when. Actions an admin takes on their *own* notebooks write nothing — an audit log that records ordinary work stops being read, and a log nobody reads is not a control.

`admin_actions.admin_user_id` is `ON DELETE RESTRICT`. A user who has taken admin actions cannot be deleted out of the record.

### 3.6 The verifier is an interface, so tests never touch the network

`IdentityVerifier` is a `typing.Protocol` with two implementations, selected by `auth_provider` config — the same pattern as `ObjectStorageProtocol` and `RerankerProtocol`.

`FirebaseIdentityVerifier` validates real tokens. `DevIdentityVerifier` accepts `dev:<email>` and synthesizes an identity, so unit tests, integration tests, the CLI scripts and offline development need no Firebase project and no network. It refuses to construct when the environment is production.

## 4. Data model

### 4.1 New table — `users`

| Column | Type | Constraints | Notes |
|---|---|---|---|
| id | UUID | PK, default uuid4 | Internal identity; every FK points here, never at the Firebase UID |
| firebase_uid | VARCHAR(128) | UNIQUE, NOT NULL | The `sub` claim. Stable across provider linking |
| email | VARCHAR(320) | UNIQUE, NOT NULL | From the token. Firebase is configured one-account-per-email |
| display_name | VARCHAR(255) | NULLABLE | Provider-supplied, refreshed on each sign-in |
| photo_url | VARCHAR(1000) | NULLABLE | Provider-supplied avatar |
| auth_providers | JSONB | NOT NULL, default `[]` | `["google.com"]`, `["github.com","google.com"]` — observability, not authorization |
| role | ENUM('user','admin') | NOT NULL, default 'user' | The authority on permission (§3.2) |
| is_active | BOOLEAN | NOT NULL, default true | Local kill switch, checked every request |
| last_seen_at | TIMESTAMP(tz) | NULLABLE | Throttled write (§5.3) |
| created_at | TIMESTAMP(tz) | NOT NULL, default now() | |
| updated_at | TIMESTAMP(tz) | NOT NULL, auto-update | |

**Indexes:** unique on `firebase_uid` (the per-request lookup), unique on `email` (bootstrap and admin search).

No password hash, no salt, no reset token, no session table. That absence is the point of §3.1.

### 4.2 New table — `admin_actions`

| Column | Type | Constraints | Notes |
|---|---|---|---|
| id | UUID | PK, default uuid4 | |
| admin_user_id | UUID | FK → users.id, NOT NULL, ON DELETE RESTRICT | The trail outlives the convenience of deleting an account |
| action | VARCHAR(64) | NOT NULL | `read_notebook` \| `delete_notebook` \| `read_source` \| `read_chat_session` \| `change_role` \| `deactivate_user` \| `reactivate_user` |
| target_type | VARCHAR(32) | NOT NULL | `user` \| `notebook` \| `source` \| `chat_session` |
| target_id | UUID | NOT NULL | Not an FK — the row must survive the target's deletion |
| target_owner_id | UUID | FK → users.id, NULLABLE, ON DELETE SET NULL | Whose data was reached |
| detail_json | JSONB | NULLABLE | e.g. `{"from":"user","to":"admin"}` |
| created_at | TIMESTAMP(tz) | NOT NULL, default now() | |

**Indexes:** `(admin_user_id, created_at DESC)`, `(target_type, target_id, created_at DESC)`.

`target_id` is deliberately not a foreign key: the most important row in an audit log is often the one describing something that no longer exists.

### 4.3 Changes to existing tables

| Table | Change | Rationale |
|---|---|---|
| `notebooks` | `+ user_id UUID FK → users.id NOT NULL, ON DELETE CASCADE` | The single ownership edge (§3.3). Index `(user_id, updated_at DESC)` — the "my notebooks" query |
| `llm_calls` | `+ user_id UUID FK → users.id NULLABLE, ON DELETE SET NULL` | Per-user spend for the admin usage view. Nullable and SET NULL for the same reason `notebook_id` is: spend history outlives the account. Index `(user_id, created_at DESC)` |

Both are additive. The migration backfills `notebooks.user_id` from a bootstrap admin before applying `NOT NULL`.

## 5. Request path

### 5.1 Verification

`FirebaseIdentityVerifier.verify(token)` checks the RS256 signature against Google's public certificates, then `iss == https://securetoken.google.com/{project_id}`, `aud == {project_id}`, `exp`, `iat`, and a non-empty `sub`. Certificates are cached in-process and refreshed per their `Cache-Control` max-age, so **steady-state verification makes no network call.**

`check_revoked` is left off. Enabling it costs an Identity Toolkit round trip per request to buy a revocation guarantee that `users.is_active` already provides locally and faster.

### 5.2 Just-in-time provisioning

There is no registration endpoint. The first valid token bearing an unknown `firebase_uid` inserts a `users` row inside the request. Role is `admin` if the token's email is in `bootstrap_admin_emails`, otherwise `user` — which is how the first administrator exists without a seed script.

The insert is `ON CONFLICT (firebase_uid) DO UPDATE`, so two concurrent first requests produce one user, not an integrity error.

### 5.3 Dependencies

Three FastAPI dependencies carry the entire enforcement surface:

| Dependency | Does | Raises |
|---|---|---|
| `current_user` | Verify token → load or provision user → reject if inactive → cache on `request.state` | 401 missing/invalid/expired, 403 disabled |
| `require_admin` | `current_user` + role check | 403 |
| `owned_notebook(id)` | `current_user` + load notebook + owner check; admin bypasses and writes an `admin_actions` row | 404 |

`last_seen_at` is written at most once per `auth_last_seen_throttle_seconds` (default 300) per user, so a chat session does not turn every SSE request into a database write.

### 5.4 Error contract

| Condition | Status | `error.code` | Client behavior |
|---|---|---|---|
| No/malformed `Authorization` header | 401 | `AUTH_MISSING_TOKEN` | Redirect to sign-in |
| Bad signature, wrong audience, wrong issuer | 401 | `AUTH_INVALID_TOKEN` | Sign out |
| `exp` in the past | 401 | `AUTH_TOKEN_EXPIRED` | Refresh via SDK and **retry once** — distinct from the above precisely so this is not a sign-out |
| `is_active = false` | 403 | `AUTH_ACCOUNT_DISABLED` | Show a terminal message; do not retry |
| Non-admin on `/admin/*` | 403 | `AUTH_FORBIDDEN` | |
| Notebook not owned, caller not admin | 404 | `NOTEBOOK_NOT_FOUND` | Indistinguishable from a nonexistent ID (§3.4) |

## 6. API surface

**Added:**

| Method | Path | Role | Description |
|---|---|---|---|
| GET | `/me` | any | Current profile, role, notebook count |
| GET | `/admin/users` | admin | List users with notebook and spend totals |
| PATCH | `/admin/users/{id}` | admin | Set `role` and/or `is_active` (see lockout rules below) |
| GET | `/admin/notebooks` | admin | All notebooks with owner |
| GET | `/admin/usage` | admin | System-wide cost, grouped by user, model, or operation |
| GET | `/admin/audit` | admin | The `admin_actions` log, filterable by admin and target |

`PATCH /admin/users/{id}` enforces two rules, both guarding the same failure — an administrator locking the system out of itself:

| Rule | Status on violation |
|---|---|
| An admin cannot change their own `role` or `is_active` | 409 `ADMIN_SELF_MODIFICATION` |
| The last active admin cannot be demoted or deactivated | 409 `ADMIN_LAST_ACTIVE` |

**No `/auth/login`, `/auth/callback`, `/auth/refresh` or `/auth/logout` exists.** Sign-in, token refresh and sign-out are entirely client-side Firebase SDK operations. This is the most visible consequence of §3.1 and the fastest way to explain the design.

**Unchanged in shape, now scoped:** `GET /notebooks` returns only the caller's notebooks. `POST /notebooks` stamps `user_id` from `current_user`. Every `/notebooks/{id}/…` route resolves through `owned_notebook`. `/health` and `/live` stay unauthenticated — a liveness probe that needs a token is not a liveness probe.

## 7. Configuration

```python
# Auth
auth_enabled: bool = True
auth_provider: Literal["firebase", "dev"] = "firebase"
firebase_project_id: str | None = None
firebase_credentials_path: str | None = None      # service account JSON
bootstrap_admin_emails: list[str] = []            # JIT-provisioned as admin
auth_last_seen_throttle_seconds: int = 300
admin_audit_enabled: bool = True                  # off only for local dev
```

`auth_enabled = False` runs every request as a synthetic local user. It exists so that `docker compose up` still yields a working system with no Firebase project. Both it and `auth_provider = "dev"` are **refused at startup** when the environment is production — a verifier that accepts `dev:someone@example.com` as proof of identity is a development tool, and the process that reads the config is the only place that can enforce it.

## 8. Module placement

| Path | Contains | Why here |
|---|---|---|
| `src/models/user.py` | `User`, `UserRole` | Ordinary application state |
| `src/models/admin_action.py` | `AdminAction`, `AdminActionType` | |
| `src/services/identity.py` | `IdentityVerifier` protocol, Firebase and dev implementations | Thin infrastructure wrapper, no business logic — the same shape as `services/storage.py` |
| `src/api/auth.py` | `current_user`, `require_admin`, `owned_notebook`, audit helper | Permission *is* business logic and belongs at the entry point, not in the wrapper |
| `src/api/routes/admin.py` | `/admin/*` handlers | |

**`src/rag/` is untouched.** The dependency rule holds unchanged: the engine still receives plain objects from a caller that has already decided the caller is allowed to ask.

Workers have no user. When the ingestion worker writes an `llm_calls` row it resolves `notebooks.user_id` from the notebook it is already loading, so no job payload changes.

## 9. Testing

| Level | Covers | Needs |
|---|---|---|
| Unit | Verifier claim validation (expired, wrong `aud`, wrong `iss`, bad signature) against locally generated keypairs | Nothing |
| Unit | Dependency behavior: 401/403/404 matrix, admin bypass, JIT provisioning, bootstrap-admin promotion | `DevIdentityVerifier` |
| Unit | Audit rows written on cross-user access, **not** written on own-resource access | In-memory DB |
| Integration | Two users cannot see each other's notebooks, sources, chat, or usage | Docker services |

The 404-not-403 rule gets an explicit test, because it is the kind of property a later refactor silently converts into a 403.

## 10. Known limits

| Limit | Consequence | Mitigation |
|---|---|---|
| Firebase-side account disable propagates on token expiry | Up to 60 min of continued access | `users.is_active` is checked every request and is immediate; disabling in the admin UI sets both |
| Admin can read any content | A compromised admin account reaches everything | Mandatory audit trail (§3.5); `bootstrap_admin_emails` is small and reviewed in config |
| One DB round trip per authenticated request | ~1ms added latency | Indexed unique lookup; accepted deliberately in exchange for immediate role and revocation semantics (§3.2) |
| Firebase is a hard dependency of the production path | Outage blocks sign-in | Existing sessions keep working for up to an hour; the verifier interface (§3.6) means replacing the provider is one implementation |

## 11. Rollout

1. Migration: `users`, `admin_actions`, `notebooks.user_id` (nullable), `llm_calls.user_id`.
2. `services/identity.py` + `api/auth.py` + `DevIdentityVerifier`, with `auth_enabled = False`. Full test suite green with no Firebase project.
3. Apply dependencies to every route; scope `GET /notebooks`. Still `auth_enabled = False`.
4. Backfill `notebooks.user_id`, apply `NOT NULL`.
5. `FirebaseIdentityVerifier` + frontend Firebase SDK sign-in. Flip `auth_enabled = True`.
6. `/admin/*` routes and the audit helper.

Steps 1–4 are invisible to users and independently revertable. Nothing before step 5 requires a Firebase project to exist.
