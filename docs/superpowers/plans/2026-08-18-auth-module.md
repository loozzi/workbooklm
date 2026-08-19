# Auth Module Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the identity and permission foundation from `docs/superpowers/specs/2026-08-18-authentication-design.md` — `users` and `admin_actions` tables, a swappable identity verifier, the `current_user` / `require_admin` FastAPI dependencies, and the admin routes that do not depend on tables Phase 2 has yet to create.

**Architecture:** Firebase Authentication is the authority on *who the caller is*; PostgreSQL is the authority on *what they may do*. `src/services/identity.py` turns a bearer token into a `VerifiedIdentity` behind a `Protocol` with a Firebase implementation and a dev implementation. `src/api/auth.py` turns that identity into a `User` row (provisioning it just-in-time on first sight) and makes the permission decision. `src/rag/` is untouched.

**Tech Stack:** Python 3.13, FastAPI, SQLAlchemy 2.0 async + asyncpg, Alembic, pydantic-settings, `firebase-admin` SDK, pytest + pytest-asyncio, aiosqlite (unit tests only).

## Running the tests

Every per-file test command in this plan is written as:

```bash
cd src && uv run pytest -c pyproject.toml ../tests/path/to/test.py -v
```

The `-c pyproject.toml` is required, not decoration. Passing a path outside
`src/` makes pytest derive its rootdir from that path's ancestry, land on the
repo root, find no test config there, and silently drop the `pythonpath = ["."]`
setting — so the test file fails to collect with `ModuleNotFoundError: No module
named 'config'`. Naming the config file pins the rootdir back to `src/`.

`make test` from the repo root is unaffected and runs the whole suite.

---

## Global Constraints

- Every command runs from `src/` — that is where `pyproject.toml` and the uv venv live. `make test`, `make lint`, `make migrate` already do the `cd` for you.
- Line length 100. Ruff rules `E,F,I,UP,B,SIM`. First-party imports: `api`, `config`, `eval`, `models`, `rag`, `services`.
- Every new model MUST be imported in `src/models/__init__.py`. Alembic autogenerate only sees what is registered on `Base.metadata`; a model nobody imports reads as "drop this table".
- Every file starts with a `# /src/path/to/file.py` style path comment, matching the existing files.
- **`src/rag/` gets no changes of any kind.** The dependency rule holds: the engine never learns there is a web server, a database, or a user.
- CHECK constraints on enum-backed columns must be declared **explicitly** in
  `__table_args__`, never via `Enum(create_constraint=True)`. Alembic's
  `all_table_check_constraints` filters out type-bound constraints on the metadata
  side (`alembic/util/sqla_compat.py:527`) while the reflected database side still
  reports them, so a type-bound CHECK makes every future `alembic revision
  --autogenerate` propose a spurious `DROP CONSTRAINT` — forever. An explicit
  `CheckConstraint` emits identical DDL and stays visible to autogenerate. Build its
  IN-clause from the Python enum so the enum remains the single source of truth.
- Enum columns render their **values** (`'user'`, `'admin'`), never their Python names. Always pass `values_callable=lambda enum: [member.value for member in enum]`.
- Models must run on both PostgreSQL and SQLite. Use `sa.JSON().with_variant(JSONB(), "postgresql")` for JSON columns and `sqlalchemy.Uuid` (the default for `Mapped[uuid.UUID]`) for UUIDs. Unit tests use in-memory SQLite so the suite needs no Docker.
- Tests never reach the network. `DevIdentityVerifier` is what makes that true.

## Scope

Implemented here (spec rollout steps 1–3, plus the parts of step 6 that stand alone):

- `users` + `admin_actions` tables and their migration
- `services/identity.py` — `IdentityVerifier` protocol, Firebase and dev implementations
- `api/auth.py` — `current_user`, `require_admin`, JIT provisioning, the audit helper
- `GET /me`, `GET /admin/users`, `PATCH /admin/users/{id}`, `GET /admin/audit`
- The `error.code` envelope the auth error contract is written against

**Deliberately deferred**, because the tables they read do not exist yet — `src/models/notebook.py`, `source.py`, `chat.py`, `ingestion_job.py` are empty files and the baseline migration creates no tables:

| Spec item | Blocked on |
|---|---|
| `notebooks.user_id`, `llm_calls.user_id` (spec §4.3) | those tables |
| `owned_notebook(id)` dependency (spec §5.3) | `notebooks` |
| `/me` notebook count (spec §6) | `notebooks` |
| `GET /admin/notebooks`, `GET /admin/usage` (spec §6) | `notebooks`, `llm_calls` |
| `NOTEBOOK_NOT_FOUND` 404-not-403 rule (spec §3.4) | `notebooks` |
| Cross-user isolation integration test (spec §9) | `notebooks`, `sources`, chat |

These land with Phase 2, when the tables they hang off are created. The two `admin_actions` values they will use (`read_notebook`, `delete_notebook`, `read_source`, `read_chat_session`) are defined here so the enum does not have to change then.

## Deviations from the spec, and why

1. **Config is nested, not flat.** The spec §7 lists `auth_enabled`, `auth_provider`, … as flat fields. `src/config.py` groups every other concern into a nested `BaseModel` (`database`, `qdrant`, `storage`, …) read through `WORKBOOKLM_<GROUP>__<FIELD>`. Auth follows the house pattern: `AuthSettings` with `enabled`, `provider`, … read as `WORKBOOKLM_AUTH__ENABLED`. Same fields, same defaults, same meanings.
2. **JIT provisioning is SELECT → INSERT → catch `IntegrityError` → re-SELECT, not `ON CONFLICT DO UPDATE`.** It gives the identical guarantee the spec asks for (two concurrent first requests produce one user, not an integrity error), costs the same one round trip in the steady state, and — unlike the dialect-specific `on_conflict_do_update` construct — runs unchanged on SQLite, which is what lets the dependency tests skip Docker.
3. **`FirebaseIdentityVerifier`'s unit tests cover error mapping, not signature math.** Choosing `firebase-admin` means `exp`, `aud`, `iss` and RS256 validation are the SDK's job, tested upstream. Our tests pin the contract we own: which SDK exception becomes `ExpiredTokenError` vs `InvalidTokenError`, and how a claims dict becomes a `VerifiedIdentity`.
4. **`ADMIN_LAST_ACTIVE` cannot currently fire through HTTP.** `ADMIN_SELF_MODIFICATION` is checked first, so the acting admin is always an active admin other than the target, and at least one always remains. The guard is implemented and unit-tested anyway: it is what stops a future relaxation of the self-modification rule from locking every admin out of the system.

## File Structure

| Path | Responsibility |
|---|---|
| `src/config.py` *(modify)* | `AuthSettings` group; the production guard that refuses a dev verifier |
| `src/models/base.py` *(modify)* | `TimestampMixin` — `created_at` / `updated_at`, shared by every table from here on |
| `src/models/user.py` *(create)* | `UserRole`, `User` |
| `src/models/admin_action.py` *(create)* | `AdminActionType`, `AdminActionTarget`, `AdminAction` |
| `src/models/__init__.py` *(modify)* | Import registration for autogenerate |
| `src/alembic/versions/<rev>_users_and_admin_actions.py` *(create)* | The migration |
| `src/services/identity.py` *(create)* | Token → claims. Infrastructure wrapper, no permission logic |
| `src/api/errors.py` *(create)* | `ApiError` + the `{"error": {"code", "message"}}` envelope |
| `src/api/dependencies.py` *(modify)* | `get_session`, `get_identity_verifier` |
| `src/api/auth.py` *(create)* | Claims → decision. `current_user`, `require_admin`, JIT provisioning, audit helper |
| `src/api/routes/me.py` *(create)* | `GET /me` |
| `src/api/routes/admin.py` *(create)* | `/admin/users`, `/admin/audit` |
| `src/api/app.py` *(modify)* | Build the verifier, register the error handler and the new routers |
| `tests/conftest.py` *(modify)* | SQLite engine, session, app client, dev-token helpers |

---

### Task 1: Auth configuration and the production guard

**Files:**
- Modify: `src/config.py`
- Modify: `src/pyproject.toml`
- Modify: `src/.env.example`
- Test: `tests/unit/test_config_auth.py`

**Interfaces:**
- Consumes: nothing
- Produces: `config.AuthSettings` with fields `enabled: bool`, `provider: Literal["firebase","dev"]`, `firebase_project_id: str | None`, `firebase_credentials_path: str | None`, `bootstrap_admin_emails: list[str]`, `last_seen_throttle_seconds: int`, `admin_audit_enabled: bool`; `Settings.auth: AuthSettings`.

- [ ] **Step 1: Add the dependencies**

In `src/pyproject.toml`, add to `dependencies` (keep the list alphabetical):

```toml
    "firebase-admin>=6.5.0",
```

and to `[dependency-groups].dev`:

```toml
    "aiosqlite>=0.20.0",
```

Run: `make sync`

- [ ] **Step 2: Write the failing test**

Create `tests/unit/test_config_auth.py`:

```python
# /tests/unit/test_config_auth.py
"""The auth configuration group, and the one thing it must refuse to do.

`Settings(_env_file=None)` throughout: these tests assert on defaults and explicit
values, and a developer's src/.env would otherwise decide whether they pass.
"""

import pytest
from pydantic import ValidationError

from config import AuthSettings, Settings


def test_auth_defaults_to_firebase_and_enabled() -> None:
    """Safe by default: auth on, Firebase, no bootstrap admins. A project id is
    supplied here because the defaults alone are deliberately not a bootable
    configuration — see test_firebase_provider_requires_a_project_id."""
    auth = Settings(_env_file=None, auth=AuthSettings(firebase_project_id="p")).auth
    assert auth.enabled is True
    assert auth.provider == "firebase"
    assert auth.bootstrap_admin_emails == []
    assert auth.last_seen_throttle_seconds == 300
    assert auth.admin_audit_enabled is True


def test_bootstrap_admin_emails_accepts_a_comma_separated_string() -> None:
    """A .env file holds strings, not JSON arrays. Both spellings must work."""
    auth = AuthSettings(bootstrap_admin_emails="Boss@Example.com, second@example.com")
    assert auth.bootstrap_admin_emails == ["boss@example.com", "second@example.com"]


def test_bootstrap_admin_emails_are_lowercased() -> None:
    """Comparison against a token's email must not turn on the caller's shift key."""
    auth = AuthSettings(bootstrap_admin_emails=["Boss@Example.COM"])
    assert auth.bootstrap_admin_emails == ["boss@example.com"]


def test_production_refuses_the_dev_verifier() -> None:
    with pytest.raises(ValidationError, match="dev"):
        Settings(
            _env_file=None,
            environment="prod",
            auth=AuthSettings(provider="dev", firebase_project_id="p"),
        )


def test_production_refuses_auth_disabled() -> None:
    with pytest.raises(ValidationError, match="auth"):
        Settings(
            _env_file=None,
            environment="prod",
            auth=AuthSettings(enabled=False, firebase_project_id="p"),
        )


def test_firebase_provider_requires_a_project_id() -> None:
    """aud and iss are both checked against the project id — without it there is
    nothing to verify a token against."""
    with pytest.raises(ValidationError, match="firebase_project_id"):
        Settings(_env_file=None, auth=AuthSettings(provider="firebase"))


def test_dev_provider_needs_no_project_id() -> None:
    settings = Settings(_env_file=None, environment="test", auth=AuthSettings(provider="dev"))
    assert settings.auth.firebase_project_id is None
```

- [ ] **Step 3: Run the test to verify it fails**

Run: `cd src && uv run pytest -c pyproject.toml ../tests/unit/test_config_auth.py -v`
Expected: FAIL — `ImportError: cannot import name 'AuthSettings' from 'config'`

- [ ] **Step 4: Implement `AuthSettings`**

In `src/config.py`, add `model_validator` to the pydantic import line:

```python
from pydantic import BaseModel, Field, field_validator, model_validator
```

Add the class after `LLMSettings` and before `Settings`:

```python
class AuthSettings(BaseModel):
    """Identity is delegated to Firebase; permission is decided here.

    `enabled = False` runs every request as a synthetic local user, so
    `docker compose up` yields a working system with no Firebase project. That
    local user is an admin — a single-user local stack with no administrator
    cannot reach /admin/* to look at itself. Both it and `provider = "dev"` are
    refused when the environment is production; see Settings._reject_dev_auth_in_production.
    """

    enabled: bool = True
    provider: Literal["firebase", "dev"] = "firebase"
    firebase_project_id: str | None = None
    firebase_credentials_path: str | None = None
    bootstrap_admin_emails: list[str] = Field(default_factory=list)
    last_seen_throttle_seconds: int = 300
    admin_audit_enabled: bool = True

    _project_id_blank = field_validator("firebase_project_id", mode="before")(_blank_to_none)
    _credentials_blank = field_validator("firebase_credentials_path", mode="before")(
        _blank_to_none
    )

    @field_validator("bootstrap_admin_emails", mode="before")
    @classmethod
    def _split_and_normalize(cls, value: object) -> object:
        """Accept "a@x.com, b@y.com" as well as a JSON list — a .env holds strings.

        Lowercased because this list is compared against a token's email claim, and
        a promotion to admin must not turn on the caller's shift key.
        """
        if isinstance(value, str):
            value = [part for part in value.split(",")]
        if isinstance(value, list):
            return [str(item).strip().lower() for item in value if str(item).strip()]
        return value
```

Register it on `Settings`, after `storage`:

```python
    auth: AuthSettings = Field(default_factory=AuthSettings)
```

And add the two validators to `Settings`:

```python
    @model_validator(mode="after")
    def _reject_dev_auth_in_production(self) -> "Settings":
        """A verifier that accepts `dev:someone@example.com` as proof of identity is a
        development tool. The process reading the config is the only place that can
        keep it out of production, so it refuses to boot rather than trusting a
        deployment checklist."""
        if self.environment != "prod":
            return self
        if not self.auth.enabled:
            raise ValueError("auth cannot be disabled when environment is 'prod'")
        if self.auth.provider == "dev":
            raise ValueError("auth provider 'dev' cannot be used when environment is 'prod'")
        return self

    @model_validator(mode="after")
    def _firebase_needs_a_project_id(self) -> "Settings":
        """`aud` and `iss` are both checked against the project id. Without one there
        is nothing to verify a token against, and every request would 401 at runtime
        instead of failing here at startup."""
        if self.auth.enabled and self.auth.provider == "firebase":
            if not self.auth.firebase_project_id:
                raise ValueError("auth.firebase_project_id is required when provider is 'firebase'")
        return self
```

- [ ] **Step 5: Run the test to verify it passes**

Run: `cd src && uv run pytest -c pyproject.toml ../tests/unit/test_config_auth.py -v`
Expected: PASS, 7 tests

- [ ] **Step 6: Keep the existing suite bootable**

The validator added in Step 4 means `get_settings()` now refuses a configuration
that says "use Firebase" without naming a project. That is the intent — a
verifier with nothing to verify against would 401 every request instead of
failing at startup — but a developer's existing `src/.env` predates this group
and carries no `WORKBOOKLM_AUTH__*` keys, so `get_settings()` raises and the
existing integration tests and `make api` stop working.

`src/.env` is gitignored (`src/.gitignore` line 153), so this is a local
environment fix, not a commit. Append the same block Step 7 adds to
`.env.example`:

```bash
cat >> src/.env <<'ENVEOF'

# AUTH
WORKBOOKLM_AUTH__ENABLED=false
WORKBOOKLM_AUTH__PROVIDER=dev
WORKBOOKLM_AUTH__FIREBASE_PROJECT_ID=
WORKBOOKLM_AUTH__FIREBASE_CREDENTIALS_PATH=
WORKBOOKLM_AUTH__BOOTSTRAP_ADMIN_EMAILS=
WORKBOOKLM_AUTH__LAST_SEEN_THROTTLE_SECONDS=300
WORKBOOKLM_AUTH__ADMIN_AUDIT_ENABLED=true
ENVEOF
```

Verify: `cd src && uv run python -c "from config import get_settings; print(get_settings().auth)"`
Expected: prints the settings, no exception.

Then confirm nothing regressed: `cd src && uv run pytest -c pyproject.toml ../tests/integration/test_health.py -v`
Expected: PASS (or skip if a dependency is down) — never a ValidationError.

- [ ] **Step 7: Document the settings in `.env.example`**

Append to `src/.env.example`:

```bash

# AUTH
# Identity comes from Firebase; the role that decides permission lives in Postgres.
# ENABLED=false runs every request as a synthetic local admin — no Firebase project
# needed for `docker compose up`. ENABLED=false and PROVIDER=dev are both refused
# at startup when ENVIRONMENT=prod.
WORKBOOKLM_AUTH__ENABLED=false
WORKBOOKLM_AUTH__PROVIDER=dev
WORKBOOKLM_AUTH__FIREBASE_PROJECT_ID=
# Service account JSON. Blank falls back to Google's default credential chain.
WORKBOOKLM_AUTH__FIREBASE_CREDENTIALS_PATH=
# Comma-separated. These emails are provisioned as admin on first sign-in — which
# is how the first administrator exists without a seed script.
WORKBOOKLM_AUTH__BOOTSTRAP_ADMIN_EMAILS=
WORKBOOKLM_AUTH__LAST_SEEN_THROTTLE_SECONDS=300
WORKBOOKLM_AUTH__ADMIN_AUDIT_ENABLED=true
```

Note the defaults here are the *local development* ones (`ENABLED=false`), which differ from the code defaults (`ENABLED=true`, `PROVIDER=firebase`) on purpose: the code is safe by default, and the example file is what a developer with no Firebase project needs.

- [ ] **Step 8: Lint and commit**

```bash
make lint
git add src/config.py src/pyproject.toml src/uv.lock src/.env.example tests/unit/test_config_auth.py
git commit -m "feat(auth): add AuthSettings and refuse dev identity in production"
```

---

### Task 2: The `users` and `admin_actions` models

**Files:**
- Modify: `src/models/base.py`
- Create: `src/models/user.py`
- Create: `src/models/admin_action.py`
- Modify: `src/models/__init__.py`
- Modify: `tests/conftest.py`
- Test: `tests/unit/models/test_user.py`

**Interfaces:**
- Consumes: nothing
- Produces:
  - `models.base.TimestampMixin` — `created_at: datetime`, `updated_at: datetime`
  - `models.user.UserRole` — `StrEnum` with `USER = "user"`, `ADMIN = "admin"`
  - `models.user.User` — `id, firebase_uid, email, display_name, photo_url, auth_providers, role, is_active, last_seen_at, created_at, updated_at`
  - `models.admin_action.AdminActionType` — `READ_NOTEBOOK, DELETE_NOTEBOOK, READ_SOURCE, READ_CHAT_SESSION, CHANGE_ROLE, DEACTIVATE_USER, REACTIVATE_USER`
  - `models.admin_action.AdminActionTarget` — `USER, NOTEBOOK, SOURCE, CHAT_SESSION`
  - `models.admin_action.AdminAction` — `id, admin_user_id, action, target_type, target_id, target_owner_id, detail_json, created_at`

- [ ] **Step 1: Add the shared test fixtures**

`tests/conftest.py` is currently empty. Write it:

```python
# /tests/conftest.py
"""Fixtures shared by the whole suite.

The database here is in-memory SQLite, not Postgres: the unit tests must run on a
clean checkout with no Docker. That is affordable because every model is written to
render on both dialects — JSON columns via `.with_variant(JSONB, "postgresql")`,
UUIDs via SQLAlchemy's dialect-aware `Uuid`. The Postgres-specific behavior that
SQLite cannot stand in for lives in tests/integration/ and skips when the stack is down.
"""

from collections.abc import AsyncIterator

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from models import Base


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    """A fresh schema per test.

    StaticPool is not an optimization: `:memory:` gives every *connection* its own
    empty database, so without a single shared connection the session that writes a
    row and the session that reads it would be looking at different databases.
    """
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest.fixture
async def session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        yield session
```

- [ ] **Step 2: Write the failing test**

Create `tests/unit/models/test_user.py`:

```python
# /tests/unit/models/test_user.py
"""The two tables identity adds, and the constraints that make them trustworthy."""

import uuid

import pytest
from sqlalchemy import select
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
    database would hold 'ADMIN' and every hand-written query would miss."""
    await _make_user(session, "boss@example.com", role=UserRole.ADMIN)
    stored = await session.scalar(select(User.role).where(User.email == "boss@example.com"))
    assert stored is UserRole.ADMIN
    assert UserRole.ADMIN.value == "admin"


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


async def test_target_id_is_not_a_foreign_key(session: AsyncSession) -> None:
    """The most important row in an audit log is often the one describing something
    that no longer exists. A dangling target_id must be storable."""
    admin = await _make_user(session, "admin@example.com", role=UserRole.ADMIN)
    session.add(
        AdminAction(
            admin_user_id=admin.id,
            action=AdminActionType.DELETE_NOTEBOOK,
            target_type=AdminActionTarget.NOTEBOOK,
            target_id=uuid.uuid4(),
            target_owner_id=None,
        )
    )
    await session.commit()
    assert await session.scalar(select(AdminAction)) is not None
```

- [ ] **Step 3: Run the test to verify it fails**

Run: `cd src && uv run pytest -c pyproject.toml ../tests/unit/models/test_user.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'models.user'`

- [ ] **Step 4: Add `TimestampMixin` to `src/models/base.py`**

Add the imports and the class below the existing `Base`:

```python
from datetime import datetime

from sqlalchemy import DateTime, MetaData, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class TimestampMixin:
    """created_at / updated_at, defaulted by the database rather than by Python.

    server_default means a row inserted by a migration or by hand gets the columns
    too, and every row's timestamp comes from one clock — the database's — instead of
    from whichever machine happened to run the insert.
    """

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
```

- [ ] **Step 5: Create `src/models/user.py`**

```python
# /src/models/user.py

import enum
import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Enum, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base, TimestampMixin

# JSONB on Postgres, plain JSON everywhere else. The variant is what lets the unit
# tests run the real models against SQLite instead of a stand-in.
JSON_LIST = JSON().with_variant(JSONB(), "postgresql")

def enum_values(enum_class: type[enum.Enum]) -> list[str]:
    """Enum columns must render their values ('user'), not their Python member names
    ('USER') — otherwise the database holds a spelling no hand-written query uses."""
    return [member.value for member in enum_class]


class UserRole(enum.StrEnum):
    USER = "user"
    ADMIN = "admin"


class User(TimestampMixin, Base):
    """Identity mirrored from Firebase, plus the one column Firebase does not own.

    No password hash, no salt, no reset token, no session table. That absence is the
    whole argument for delegating identity: none of it is code this project has to
    get right.

    `role` is authoritative and is read from here on every request, never from a
    token claim — a claim is baked into a token that lives up to an hour, so a
    demotion would not take effect until the client refreshed. The same query
    returns `is_active`, which is this system's own revocation switch and is
    immediate.
    """

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # The token's `sub` claim, and the per-request lookup. Stable across provider
    # linking, which is why nothing else in the schema points at it — every foreign
    # key targets `id`, because the provider is replaceable and our keys are not.
    firebase_uid: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(255))
    photo_url: Mapped[str | None] = mapped_column(String(1000))
    # ["google.com"], ["github.com", "google.com"]. Observability only — never read
    # for an authorization decision.
    auth_providers: Mapped[list[str]] = mapped_column(
        JSON_LIST, nullable=False, default=list, server_default=text("'[]'")
    )
    role: Mapped[UserRole] = mapped_column(
        Enum(UserRole, name="user_role", values_callable=enum_values),
        nullable=False,
        default=UserRole.USER,
        server_default=UserRole.USER.value,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    # Written at most once per auth.last_seen_throttle_seconds — an SSE chat must
    # not turn every request into a database write.
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def __repr__(self) -> str:
        return f"<User {self.email} role={self.role.value} active={self.is_active}>"
```

- [ ] **Step 6: Create `src/models/admin_action.py`**

```python
# /src/models/admin_action.py

import enum
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, Index, func
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base
from models.user import JSON_LIST, enum_values


class AdminActionType(enum.StrEnum):
    """Every action an admin can take against data that is not theirs.

    The four notebook and source values are unused until Phase 2 creates those
    tables. They are defined now so the column's CHECK constraint does not have to
    change when `owned_notebook` lands.
    """

    READ_NOTEBOOK = "read_notebook"
    DELETE_NOTEBOOK = "delete_notebook"
    READ_SOURCE = "read_source"
    READ_CHAT_SESSION = "read_chat_session"
    CHANGE_ROLE = "change_role"
    DEACTIVATE_USER = "deactivate_user"
    REACTIVATE_USER = "reactivate_user"


class AdminActionTarget(enum.StrEnum):
    USER = "user"
    NOTEBOOK = "notebook"
    SOURCE = "source"
    CHAT_SESSION = "chat_session"


class AdminAction(Base):
    """The audit trail that pays for admin's reach.

    One row per action an admin takes against a resource they do *not* own. Actions
    on their own data write nothing: a log that records ordinary work stops being
    read, and a log nobody reads is not a control.

    No `updated_at` and no TimestampMixin — an audit row that can be updated is not
    an audit row.
    """

    __tablename__ = "admin_actions"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # RESTRICT: the trail outlives the convenience of deleting an account. A user
    # who has taken admin actions cannot be deleted out of the record.
    admin_user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    # native_enum=False renders VARCHAR + CHECK rather than a Postgres ENUM type:
    # adding a value to an audit vocabulary should be an ordinary migration, not an
    # ALTER TYPE that cannot run inside a transaction.
    action: Mapped[AdminActionType] = mapped_column(
        Enum(AdminActionType, native_enum=False, length=64, values_callable=enum_values),
        nullable=False,
    )
    target_type: Mapped[AdminActionTarget] = mapped_column(
        Enum(AdminActionTarget, native_enum=False, length=32, values_callable=enum_values),
        nullable=False,
    )
    # Deliberately not a foreign key — the most important row in an audit log is
    # often the one describing something that no longer exists.
    target_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    target_owner_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    detail_json: Mapped[dict | None] = mapped_column(JSON_LIST)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        # "what did this admin do" and "who touched this resource" — the only two
        # questions an audit log is ever asked.
        Index("ix_admin_actions_admin_user_id_created_at", "admin_user_id", created_at.desc()),
        Index(
            "ix_admin_actions_target_created_at",
            "target_type",
            "target_id",
            created_at.desc(),
        ),
    )
```

Note: the `Index(...)` entries reference `created_at.desc()`, which requires `created_at` to be defined as a class attribute before `__table_args__` — it is. If SQLAlchemy rejects the expression form, fall back to `Index("...", "admin_user_id", text("created_at DESC"))` with `text` imported from `sqlalchemy`.

- [ ] **Step 7: Register the models for autogenerate**

Replace the body of `src/models/__init__.py`:

```python
# /src/models/__init__.py
"""ORM models.

Every model must be imported here. Alembic autogenerate only sees what has been
registered on Base.metadata by import time, and a table missing from metadata reads
as "drop this table" in the generated migration.
"""

from models.admin_action import AdminAction, AdminActionTarget, AdminActionType
from models.base import Base, TimestampMixin
from models.user import User, UserRole

__all__ = [
    "AdminAction",
    "AdminActionTarget",
    "AdminActionType",
    "Base",
    "TimestampMixin",
    "User",
    "UserRole",
]
```

- [ ] **Step 8: Run the tests to verify they pass**

Run: `cd src && uv run pytest -c pyproject.toml ../tests/unit/models/test_user.py -v`
Expected: PASS, 7 tests

- [ ] **Step 9: Lint and commit**

```bash
make lint
git add src/models tests/conftest.py tests/unit/models
git commit -m "feat(auth): add users and admin_actions models"
```

---

### Task 3: The migration

**Files:**
- Create: `src/alembic/versions/<generated>_users_and_admin_actions.py`
- Test: `tests/integration/test_auth_migration.py`

**Interfaces:**
- Consumes: `models.User`, `models.AdminAction` from Task 2
- Produces: the `users` and `admin_actions` tables and the `user_role` Postgres enum type

- [ ] **Step 1: Bring the dev stack up**

Run: `make up`

- [ ] **Step 2: Autogenerate the migration**

Run: `make revision name=users_and_admin_actions`

- [ ] **Step 3: Review and correct the generated file**

Open the new file in `src/alembic/versions/`. Verify by eye:

- `down_revision` is `'ee83946dad85'` (the empty baseline).
- `users` and `admin_actions` are both created, `users` first.
- `role` is `sa.Enum('user', 'admin', name='user_role')` — **values, not `'USER'`/`'ADMIN'`**. If it generated names, `values_callable` is missing from the model; fix the model and regenerate.
- `admin_actions.action` is `sa.String(length=64)` (or `sa.Enum(..., native_enum=False)`), not a Postgres enum type.
- `admin_actions.target_id` has **no** `ForeignKeyConstraint`.
- `admin_user_id` FK carries `ondelete='RESTRICT'`; `target_owner_id` FK carries `ondelete='SET NULL'`.
- Both indexes on `admin_actions` are present, and `sa.text('created_at DESC')` appears in each.
- `downgrade()` drops both tables and **also** drops the enum type. Autogenerate usually omits the type drop; add it if missing:

```python
def downgrade() -> None:
    op.drop_table("admin_actions")
    op.drop_table("users")
    # Autogenerate creates the enum type implicitly with the table but does not drop
    # it — a second `upgrade` after a `downgrade` would then fail with "type
    # user_role already exists".
    sa.Enum(name="user_role").drop(op.get_bind(), checkfirst=True)
```

- [ ] **Step 4: Write the round-trip test**

Create `tests/integration/test_auth_migration.py`:

```python
# /tests/integration/test_auth_migration.py
"""The migration against a real Postgres.

Run `make up` first. Without Postgres the file skips rather than failing — an
integration test that goes red for missing infrastructure tells you nothing.
"""

import socket

import pytest
from sqlalchemy import text

from config import get_settings
from services.database import Database


def _reachable(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


@pytest.fixture
async def database():
    settings = get_settings().database
    if not _reachable(settings.host, settings.port):
        pytest.skip(f"No Postgres reachable at {settings.host}:{settings.port}")
    async with Database(settings) as db:
        yield db


async def test_users_table_exists_with_the_columns_the_request_path_reads(database) -> None:
    async with database.session() as session:
        columns = set(
            await session.scalars(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'users'"
                )
            )
        )
    assert {"id", "firebase_uid", "email", "role", "is_active", "last_seen_at"} <= columns


async def test_the_role_enum_holds_lowercase_values(database) -> None:
    """'USER' in the database would mean every hand-written query misses."""
    async with database.session() as session:
        labels = set(
            await session.scalars(
                text(
                    "SELECT enumlabel FROM pg_enum "
                    "JOIN pg_type ON pg_type.oid = pg_enum.enumtypid "
                    "WHERE pg_type.typname = 'user_role'"
                )
            )
        )
    assert labels == {"user", "admin"}


async def test_admin_actions_target_id_has_no_foreign_key(database) -> None:
    """An audit row must survive the deletion of what it describes."""
    async with database.session() as session:
        constrained = set(
            await session.scalars(
                text(
                    "SELECT kcu.column_name FROM information_schema.table_constraints tc "
                    "JOIN information_schema.key_column_usage kcu "
                    "  ON tc.constraint_name = kcu.constraint_name "
                    "WHERE tc.table_name = 'admin_actions' "
                    "  AND tc.constraint_type = 'FOREIGN KEY'"
                )
            )
        )
    assert "target_id" not in constrained
    assert {"admin_user_id", "target_owner_id"} <= constrained
```

- [ ] **Step 5: Apply the migration and run the test**

```bash
make migrate
cd src && uv run pytest -c pyproject.toml ../tests/integration/test_auth_migration.py -v
```
Expected: PASS, 3 tests

- [ ] **Step 6: Verify the migration is reversible**

```bash
cd src && uv run alembic downgrade -1 && uv run alembic upgrade head
```
Expected: both commands succeed. A failure on the second is almost always the enum type left behind by `downgrade()` — see Step 3.

- [ ] **Step 7: Confirm autogenerate now sees no drift**

```bash
cd src && uv run alembic revision --autogenerate -m "drift check"
```
Open the generated file: `upgrade()` and `downgrade()` must both be empty. Then delete it:

```bash
rm src/alembic/versions/*drift_check.py
```

- [ ] **Step 8: Commit**

```bash
git add src/alembic/versions tests/integration/test_auth_migration.py
git commit -m "feat(auth): migrate users and admin_actions tables"
```

---

### Task 4: The identity verifier

**Files:**
- Create: `src/services/identity.py`
- Test: `tests/unit/services/test_identity.py`

**Interfaces:**
- Consumes: `config.AuthSettings`, `config.Settings` from Task 1
- Produces:
  - `services.identity.IdentityError`, `InvalidTokenError`, `ExpiredTokenError` — `InvalidTokenError` and `ExpiredTokenError` are **siblings**, both direct subclasses of `IdentityError`
  - `services.identity.VerifiedIdentity(provider_uid: str, email: str, display_name: str | None, photo_url: str | None, providers: list[str])`
  - `services.identity.IdentityVerifier` — `Protocol` with `async def verify(self, token: str) -> VerifiedIdentity`
  - `services.identity.FirebaseIdentityVerifier(settings: AuthSettings)`
  - `services.identity.DevIdentityVerifier(environment: str)`
  - `services.identity.build_identity_verifier(settings: Settings) -> IdentityVerifier | None`

- [ ] **Step 1: Write the failing test**

Create `tests/unit/services/test_identity.py`:

```python
# /tests/unit/services/test_identity.py
"""Turning a token into claims — and nothing else. No permission decision lives here.

The Firebase tests do not exercise RS256 or `exp`: that is firebase-admin's job and
is tested upstream. What is tested here is the contract this project owns — which
SDK failure becomes which of our exceptions, and how a claims dict becomes a
VerifiedIdentity. Getting that mapping wrong is what logs every user out once an hour.
"""

import pytest
from firebase_admin import auth as firebase_auth

from config import AuthSettings, Settings
from services.identity import (
    DevIdentityVerifier,
    ExpiredTokenError,
    FirebaseIdentityVerifier,
    InvalidTokenError,
    build_identity_verifier,
    identity_from_claims,
)

# ── the dev verifier ──────────────────────────────────────────────────────────


async def test_dev_verifier_accepts_a_dev_token() -> None:
    identity = await DevIdentityVerifier("test").verify("dev:Someone@Example.com")
    assert identity.email == "someone@example.com"
    assert identity.provider_uid == "dev:someone@example.com"
    assert identity.providers == ["dev"]


async def test_dev_verifier_rejects_anything_else() -> None:
    verifier = DevIdentityVerifier("test")
    for token in ["", "someone@example.com", "Bearer x", "dev:not-an-email"]:
        with pytest.raises(InvalidTokenError):
            await verifier.verify(token)


async def test_dev_verifier_can_simulate_expiry() -> None:
    """Without this the 401 AUTH_TOKEN_EXPIRED path — the one the client must
    respond to by refreshing rather than signing out — would be untestable offline."""
    with pytest.raises(ExpiredTokenError):
        await DevIdentityVerifier("test").verify("dev-expired:someone@example.com")


def test_dev_verifier_refuses_to_exist_in_production() -> None:
    with pytest.raises(RuntimeError, match="production"):
        DevIdentityVerifier("prod")


# ── claims mapping ────────────────────────────────────────────────────────────


def test_claims_become_an_identity() -> None:
    identity = identity_from_claims(
        {
            "sub": "firebase-uid-1",
            "email": "Someone@Example.com",
            "name": "Some One",
            "picture": "https://example.com/a.png",
            "firebase": {
                "sign_in_provider": "google.com",
                "identities": {"google.com": ["1"], "email": ["someone@example.com"]},
            },
        }
    )
    assert identity.provider_uid == "firebase-uid-1"
    assert identity.email == "someone@example.com"
    assert identity.display_name == "Some One"
    assert identity.photo_url == "https://example.com/a.png"
    # "email" and "phone" are Firebase's own bookkeeping keys, not sign-in providers.
    assert identity.providers == ["google.com"]


def test_claims_fall_back_to_the_sign_in_provider() -> None:
    identity = identity_from_claims(
        {"sub": "u", "email": "a@b.com", "firebase": {"sign_in_provider": "github.com"}}
    )
    assert identity.providers == ["github.com"]


def test_claims_without_a_subject_are_invalid() -> None:
    with pytest.raises(InvalidTokenError, match="subject"):
        identity_from_claims({"email": "a@b.com"})


def test_claims_without_an_email_are_invalid() -> None:
    """users.email is UNIQUE NOT NULL and is how bootstrap_admin_emails promotes the
    first administrator. A token without one cannot be provisioned."""
    with pytest.raises(InvalidTokenError, match="email"):
        identity_from_claims({"sub": "u"})


# ── firebase error mapping ────────────────────────────────────────────────────


@pytest.fixture
def firebase_verifier(monkeypatch: pytest.MonkeyPatch) -> FirebaseIdentityVerifier:
    """Construct without initializing a real Firebase app — no credentials, no I/O."""
    monkeypatch.setattr(
        FirebaseIdentityVerifier, "_build_app", lambda self, settings: object()
    )
    return FirebaseIdentityVerifier(AuthSettings(firebase_project_id="test-project"))


async def test_an_expired_token_is_not_an_invalid_one(
    firebase_verifier: FirebaseIdentityVerifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both are 401, but one means refresh-and-continue and the other means you are
    signed out. Collapsing them produces an app that logs users out every hour."""

    def _raise(*args: object, **kwargs: object) -> None:
        raise firebase_auth.ExpiredIdTokenError("expired", cause=None)

    monkeypatch.setattr(firebase_auth, "verify_id_token", _raise)
    with pytest.raises(ExpiredTokenError):
        await firebase_verifier.verify("token")


@pytest.mark.parametrize(
    "exception",
    [
        firebase_auth.InvalidIdTokenError("bad signature"),
        firebase_auth.CertificateFetchError("unreachable", cause=None),
        ValueError("malformed"),
    ],
)
async def test_every_other_failure_is_an_invalid_token(
    firebase_verifier: FirebaseIdentityVerifier,
    monkeypatch: pytest.MonkeyPatch,
    exception: Exception,
) -> None:
    def _raise(*args: object, **kwargs: object) -> None:
        raise exception

    monkeypatch.setattr(firebase_auth, "verify_id_token", _raise)
    with pytest.raises(InvalidTokenError):
        await firebase_verifier.verify("token")


async def test_a_valid_token_yields_an_identity(
    firebase_verifier: FirebaseIdentityVerifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        firebase_auth,
        "verify_id_token",
        lambda *args, **kwargs: {"sub": "u1", "email": "a@b.com"},
    )
    identity = await firebase_verifier.verify("token")
    assert identity.provider_uid == "u1"


# ── selection ─────────────────────────────────────────────────────────────────


def test_disabled_auth_builds_no_verifier() -> None:
    settings = Settings(_env_file=None, environment="dev", auth=AuthSettings(enabled=False))
    assert build_identity_verifier(settings) is None


def test_the_dev_provider_selects_the_dev_verifier() -> None:
    settings = Settings(_env_file=None, environment="test", auth=AuthSettings(provider="dev"))
    assert isinstance(build_identity_verifier(settings), DevIdentityVerifier)
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `cd src && uv run pytest -c pyproject.toml ../tests/unit/services/test_identity.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'services.identity'`

- [ ] **Step 3: Implement `src/services/identity.py`**

```python
# /src/services/identity.py

import asyncio
from typing import Protocol, runtime_checkable

import firebase_admin
from firebase_admin import auth as firebase_auth
from firebase_admin import credentials
from pydantic import BaseModel, Field

from config import AuthSettings, Settings

# Firebase's identities map carries these alongside the real sign-in providers.
# They are bookkeeping, not providers, and `auth_providers` is meant to answer
# "which button did they click".
_NON_PROVIDER_IDENTITY_KEYS = frozenset({"email", "phone"})

_DEV_PREFIX = "dev:"
_DEV_EXPIRED_PREFIX = "dev-expired:"

# A named app so that constructing a second verifier — in a test, or in a worker
# that also boots the API package — reuses the first rather than raising.
_FIREBASE_APP_NAME = "workbooklm"


class IdentityError(Exception):
    """A token could not be turned into an identity."""


class InvalidTokenError(IdentityError):
    """Bad signature, wrong audience, wrong issuer, or unusable claims. Sign out."""


class ExpiredTokenError(IdentityError):
    """Well-formed and correctly signed, but past its `exp`. Refresh and retry.

    A sibling of InvalidTokenError, not a subclass, on purpose: the two map to
    different error codes and `except InvalidTokenError` must not swallow this one.
    """


class VerifiedIdentity(BaseModel):
    """Who the caller is, according to the identity provider. Says nothing about
    what they may do — that decision is made in api/auth.py against the database."""

    provider_uid: str
    email: str
    display_name: str | None = None
    photo_url: str | None = None
    providers: list[str] = Field(default_factory=list)


@runtime_checkable
class IdentityVerifier(Protocol):
    async def verify(self, token: str) -> VerifiedIdentity: ...


def identity_from_claims(claims: dict) -> VerifiedIdentity:
    """Map a verified claims dict onto our own shape.

    Separate from the verifier so it can be tested directly: this is the part of
    Firebase integration that is ours to get wrong.
    """
    provider_uid = claims.get("sub") or claims.get("uid")
    if not provider_uid:
        raise InvalidTokenError("token carries no subject")

    email = claims.get("email")
    if not email:
        # users.email is UNIQUE NOT NULL and is what bootstrap_admin_emails matches
        # against. A token without one cannot be provisioned.
        raise InvalidTokenError("token carries no email claim")

    firebase_claims = claims.get("firebase") or {}
    identities = firebase_claims.get("identities") or {}
    providers = sorted(key for key in identities if key not in _NON_PROVIDER_IDENTITY_KEYS)
    if not providers and firebase_claims.get("sign_in_provider"):
        providers = [firebase_claims["sign_in_provider"]]

    return VerifiedIdentity(
        provider_uid=str(provider_uid),
        email=str(email).lower(),
        display_name=claims.get("name"),
        photo_url=claims.get("picture"),
        providers=providers,
    )


class FirebaseIdentityVerifier:
    """Validates a real Firebase ID token.

    Verification makes no network call in the steady state: the SDK caches Google's
    public certificates in-process and refreshes them per their Cache-Control
    max-age. `check_revoked` is deliberately left off — it costs an Identity Toolkit
    round trip per request to buy a revocation guarantee that `users.is_active`
    already provides locally, immediately, and for free.

    The SDK is synchronous, so verification runs in a thread. It is a CPU-bound
    signature check over cached keys, not a blocking network call.
    """

    def __init__(self, settings: AuthSettings) -> None:
        if not settings.firebase_project_id:
            raise ValueError("FirebaseIdentityVerifier requires auth.firebase_project_id")
        self._app = self._build_app(settings)

    def _build_app(self, settings: AuthSettings) -> firebase_admin.App:
        """Its own method so tests can construct the verifier without credentials."""
        try:
            return firebase_admin.get_app(_FIREBASE_APP_NAME)
        except ValueError:
            pass
        # A blank credentials path falls back to Google's default credential chain,
        # which is the normal deployment path. Verification needs only the public
        # certificates either way; the credential is what would let this process act
        # on the project, which it never does.
        credential = (
            credentials.Certificate(settings.firebase_credentials_path)
            if settings.firebase_credentials_path
            else credentials.ApplicationDefault()
        )
        return firebase_admin.initialize_app(
            credential,
            {"projectId": settings.firebase_project_id},
            name=_FIREBASE_APP_NAME,
        )

    async def verify(self, token: str) -> VerifiedIdentity:
        try:
            claims = await asyncio.to_thread(
                firebase_auth.verify_id_token, token, app=self._app, check_revoked=False
            )
        except firebase_auth.ExpiredIdTokenError as exc:
            raise ExpiredTokenError(str(exc)) from exc
        except (firebase_auth.InvalidIdTokenError, firebase_auth.CertificateFetchError) as exc:
            raise InvalidTokenError(str(exc)) from exc
        except ValueError as exc:
            # The SDK raises a bare ValueError for a token that is not even a JWT.
            raise InvalidTokenError(str(exc)) from exc
        return identity_from_claims(claims)


class DevIdentityVerifier:
    """Accepts `dev:<email>` and synthesizes an identity.

    Not a convenience — it is what keeps the test suite and the CLI scripts free of
    a network dependency and of a Firebase project. `dev-expired:<email>` raises
    ExpiredTokenError so the refresh-and-retry path can be tested offline too.
    """

    def __init__(self, environment: str) -> None:
        if environment == "prod":
            raise RuntimeError(
                "DevIdentityVerifier accepts any email as proof of identity and "
                "cannot run in production"
            )

    async def verify(self, token: str) -> VerifiedIdentity:
        if token.startswith(_DEV_EXPIRED_PREFIX):
            raise ExpiredTokenError("simulated expiry")
        if not token.startswith(_DEV_PREFIX):
            raise InvalidTokenError(f"dev tokens look like {_DEV_PREFIX}<email>")

        email = token[len(_DEV_PREFIX) :].strip().lower()
        local, _, domain = email.partition("@")
        if not local or not domain:
            raise InvalidTokenError(f"{email!r} is not an email address")

        return VerifiedIdentity(
            provider_uid=f"{_DEV_PREFIX}{email}",
            email=email,
            display_name=local.replace(".", " ").replace("_", " ").title(),
            photo_url=None,
            providers=["dev"],
        )


def build_identity_verifier(settings: Settings) -> IdentityVerifier | None:
    """The verifier the app should use, or None when auth is switched off entirely.

    None rather than a permissive verifier: with auth disabled there is no token to
    verify, and a verifier that returns an identity for any input is exactly the
    thing that must not exist by accident.
    """
    if not settings.auth.enabled:
        return None
    if settings.auth.provider == "dev":
        return DevIdentityVerifier(settings.environment)
    return FirebaseIdentityVerifier(settings.auth)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `cd src && uv run pytest -c pyproject.toml ../tests/unit/services/test_identity.py -v`
Expected: PASS, 16 tests

- [ ] **Step 5: Lint and commit**

```bash
make lint
git add src/services/identity.py tests/unit/services/test_identity.py
git commit -m "feat(auth): add IdentityVerifier with firebase and dev implementations"
```

---

### Task 5: The error envelope

**Files:**
- Create: `src/api/errors.py`
- Modify: `src/api/app.py`
- Test: `tests/unit/api/test_errors.py`

**Interfaces:**
- Consumes: nothing
- Produces:
  - `api.errors.ErrorDetail(code: str, message: str)`, `api.errors.ErrorResponse(error: ErrorDetail)`
  - `api.errors.ApiError(status_code: int, code: str, message: str)`
  - `api.errors.register_error_handlers(app: FastAPI) -> None`
  - Every auth error code as a module constant: `AUTH_MISSING_TOKEN`, `AUTH_INVALID_TOKEN`, `AUTH_TOKEN_EXPIRED`, `AUTH_ACCOUNT_DISABLED`, `AUTH_FORBIDDEN`, `USER_NOT_FOUND`, `ADMIN_SELF_MODIFICATION`, `ADMIN_LAST_ACTIVE`

- [ ] **Step 1: Write the failing test**

Create `tests/unit/api/test_errors.py`:

```python
# /tests/unit/api/test_errors.py
"""The error envelope every client branches on.

The codes matter more than the status: 401 AUTH_TOKEN_EXPIRED means refresh and
retry, 401 AUTH_INVALID_TOKEN means sign out. A client cannot tell them apart from
the status alone, which is why the body carries a code at a fixed path.
"""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from api.errors import ApiError, register_error_handlers


@pytest.fixture
async def client() -> AsyncClient:
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/boom")
    async def boom() -> None:
        raise ApiError(418, "TEAPOT", "short and stout")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def test_an_api_error_becomes_its_status_and_envelope(client: AsyncClient) -> None:
    response = await client.get("/boom")
    assert response.status_code == 418
    assert response.json() == {"error": {"code": "TEAPOT", "message": "short and stout"}}
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `cd src && uv run pytest -c pyproject.toml ../tests/unit/api/test_errors.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'api.errors'`

- [ ] **Step 3: Implement `src/api/errors.py`**

```python
# /src/api/errors.py

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

# Auth error codes. A client branches on these, not on the status: 401 with
# AUTH_TOKEN_EXPIRED means refresh the token and retry once, 401 with
# AUTH_INVALID_TOKEN means sign out. Collapsing the two produces an application
# that logs its users out every hour.
AUTH_MISSING_TOKEN = "AUTH_MISSING_TOKEN"
AUTH_INVALID_TOKEN = "AUTH_INVALID_TOKEN"
AUTH_TOKEN_EXPIRED = "AUTH_TOKEN_EXPIRED"
AUTH_ACCOUNT_DISABLED = "AUTH_ACCOUNT_DISABLED"
AUTH_FORBIDDEN = "AUTH_FORBIDDEN"

USER_NOT_FOUND = "USER_NOT_FOUND"
ADMIN_SELF_MODIFICATION = "ADMIN_SELF_MODIFICATION"
ADMIN_LAST_ACTIVE = "ADMIN_LAST_ACTIVE"


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    """The shape of every 4xx this API returns. Declared as a model so it appears in
    the OpenAPI schema rather than only in a handler."""

    error: ErrorDetail


class ApiError(Exception):
    """An error with a machine-readable code, raised anywhere and rendered once.

    Raised instead of HTTPException because HTTPException's body is `{"detail": ...}`
    — a human-readable string with no stable code for a client to branch on.
    """

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.status_code = status_code
        self.code = code
        self.message = message


async def api_error_handler(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    return JSONResponse(
        status_code=exc.status_code,
        content=ErrorResponse(error=ErrorDetail(code=exc.code, message=exc.message)).model_dump(),
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, api_error_handler)
```

- [ ] **Step 4: Wire it into the app**

In `src/api/app.py`, add the import:

```python
from api.errors import register_error_handlers
```

and inside `create_app`, immediately after `app.state.settings = resolved`:

```python
    register_error_handlers(app)
```

- [ ] **Step 5: Run the test to verify it passes**

Run: `cd src && uv run pytest -c pyproject.toml ../tests/unit/api/test_errors.py -v`
Expected: PASS, 1 test

- [ ] **Step 6: Lint and commit**

```bash
make lint
git add src/api/errors.py src/api/app.py tests/unit/api/test_errors.py
git commit -m "feat(api): add the error code envelope"
```

---

### Task 6: `current_user`, `require_admin`, the audit helper, and `/me`

**Files:**
- Modify: `src/api/dependencies.py`
- Create: `src/api/auth.py`
- Create: `src/api/routes/me.py`
- Modify: `src/api/routes/__init__.py`
- Modify: `src/api/app.py`
- Modify: `tests/conftest.py`
- Test: `tests/unit/api/test_auth_dependencies.py`

**Interfaces:**
- Consumes: `models.User`, `models.UserRole`, `models.AdminAction`, `models.AdminActionType`, `models.AdminActionTarget` (Task 2); `services.identity.{IdentityVerifier, VerifiedIdentity, InvalidTokenError, ExpiredTokenError, build_identity_verifier}` (Task 4); `api.errors.{ApiError, and every code constant}` (Task 5)
- Produces:
  - `api.dependencies.get_session(request) -> AsyncIterator[AsyncSession]`, `api.dependencies.SessionDep`
  - `api.dependencies.get_identity_verifier(request) -> IdentityVerifier | None`
  - `api.auth.current_user(...) -> User`, `api.auth.CurrentUser = Annotated[User, Depends(current_user)]`
  - `api.auth.require_admin(...) -> User`, `api.auth.AdminUser = Annotated[User, Depends(require_admin)]`
  - `api.auth.record_admin_action(session, settings, *, admin, action, target_type, target_id, target_owner_id=None, detail=None) -> AdminAction | None`
  - `api.auth.LOCAL_IDENTITY: VerifiedIdentity`
  - `api.routes.me.router` and `api.routes.me.CurrentUserResponse`

**`/me` lands in this task, not the next one.** It is the smallest route that
exercises the dependency chain end to end, and without it this task's own tests
have nothing to call — every one of them would 404 and the task would have to be
committed red. `/admin/*` stays in Task 7.

- [ ] **Step 1: Extend the test fixtures**

Append to `tests/conftest.py`:

```python
from httpx import ASGITransport, AsyncClient

from api.app import create_app
from api.dependencies import get_session
from config import AuthSettings, Settings

BOOTSTRAP_ADMIN_EMAIL = "boss@example.com"


def dev_token(email: str) -> str:
    return f"dev:{email}"


def auth_header(email: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {dev_token(email)}"}


@pytest.fixture
def settings() -> Settings:
    """_env_file=None so a developer's src/.env cannot decide whether tests pass."""
    return Settings(
        _env_file=None,
        environment="test",
        auth=AuthSettings(
            enabled=True,
            provider="dev",
            bootstrap_admin_emails=[BOOTSTRAP_ADMIN_EMAIL],
        ),
    )


@pytest.fixture
async def client(settings: Settings, session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """An app wired to the in-memory database, driven without its lifespan.

    ASGITransport rather than TestClient on purpose: lifespan is what opens Postgres,
    Qdrant and MinIO, and these tests must not need any of them. get_session is
    overridden to hand out the test session, so app.state.database is never touched.
    """
    app = create_app(settings)

    async def _session_override() -> AsyncIterator[AsyncSession]:
        yield session

    app.dependency_overrides[get_session] = _session_override
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
```

Also add to the top-of-file imports: `from sqlalchemy.ext.asyncio import AsyncSession` is already there from the earlier block.

- [ ] **Step 2: Write the failing test**

Create `tests/unit/api/test_auth_dependencies.py`:

```python
# /tests/unit/api/test_auth_dependencies.py
"""The whole enforcement surface: two dependencies and one audit helper.

Every case here is reachable over HTTP against an in-memory database with the dev
verifier — no Firebase project, no Docker.
"""

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import record_admin_action
from conftest import BOOTSTRAP_ADMIN_EMAIL, auth_header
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
    from api.dependencies import get_session
    from httpx import ASGITransport, AsyncClient as Client

    from api.app import create_app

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
```

Note: `from conftest import ...` works because `pyproject.toml` sets `pythonpath = ["."]` and pytest adds the rootdir of `tests/` to `sys.path` for a conftest without `__init__.py`. If the import fails, move `BOOTSTRAP_ADMIN_EMAIL` and `auth_header` into a `tests/support.py` module and import from there instead.

- [ ] **Step 3: Run the test to verify it fails**

Run: `cd src && uv run pytest -c pyproject.toml ../tests/unit/api/test_auth_dependencies.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'api.auth'`

- [ ] **Step 4: Add the session and verifier dependencies**

In `src/api/dependencies.py`, add to the imports:

```python
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession

from services.identity import IdentityVerifier
```

and append:

```python
async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    """One session per request, closed when the request ends.

    Committing is the caller's job — Database holds no business logic and neither
    does this.
    """
    async with request.app.state.database.session() as session:
        yield session


def get_identity_verifier(request: Request) -> IdentityVerifier | None:
    """None when auth is switched off — there is no token to verify."""
    return request.app.state.identity_verifier


SessionDep = Annotated[AsyncSession, Depends(get_session)]
VerifierDep = Annotated[IdentityVerifier | None, Depends(get_identity_verifier)]
```

- [ ] **Step 5: Implement `src/api/auth.py`**

```python
# /src/api/auth.py

import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import SessionDep, SettingsDep, VerifierDep
from api.errors import (
    AUTH_ACCOUNT_DISABLED,
    AUTH_FORBIDDEN,
    AUTH_INVALID_TOKEN,
    AUTH_MISSING_TOKEN,
    AUTH_TOKEN_EXPIRED,
    ApiError,
)
from config import Settings
from models.admin_action import AdminAction, AdminActionTarget, AdminActionType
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
```

- [ ] **Step 6: Build the verifier in `create_app`**

In `src/api/app.py`, add the import:

```python
from services.identity import build_identity_verifier
```

and inside `create_app`, after `register_error_handlers(app)`:

```python
    # Built here rather than in lifespan: it opens no connection and holds no
    # socket, and constructing it is where a missing Firebase project id turns into
    # a refusal to boot instead of a 401 on every request.
    app.state.identity_verifier = build_identity_verifier(resolved)
```

- [ ] **Step 7: Implement `src/api/routes/me.py`**

The smallest route that exercises the whole dependency chain — and the endpoint
that provisions a user on their first ever request, since there is no registration
endpoint.

```python
# /src/api/routes/me.py

import uuid
from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

from api.auth import CurrentUser
from api.errors import ErrorResponse
from models.user import UserRole

router = APIRouter(tags=["identity"])


class CurrentUserResponse(BaseModel):
    """The caller's own profile.

    `firebase_uid` is deliberately absent: it is an internal join key, and a client
    that never sees it cannot come to depend on the identity provider.

    A notebook count belongs here per the API contract and lands with Phase 2, when
    the notebooks table exists.
    """

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    display_name: str | None
    photo_url: str | None
    role: UserRole
    is_active: bool
    auth_providers: list[str]
    created_at: datetime
    last_seen_at: datetime | None


@router.get(
    "/me",
    response_model=CurrentUserResponse,
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}},
    summary="The signed-in user",
)
async def me(user: CurrentUser) -> CurrentUserResponse:
    """Also the endpoint that provisions a user on their first ever request — there
    is no registration endpoint, so first sign-in is the first authenticated call."""
    return CurrentUserResponse.model_validate(user)
```

- [ ] **Step 8: Register the router**

Replace `src/api/routes/__init__.py`:

```python
# /src/api/routes/__init__.py

from api.routes import health, me

__all__ = ["health", "me"]
```

In `src/api/app.py`, change the routes import to `from api.routes import health, me` and
add below `app.include_router(health.router)`:

```python
    app.include_router(me.router)
```

- [ ] **Step 9: Run the tests to verify they pass**

Run: `cd src && uv run pytest -c pyproject.toml ../tests/unit -v`
Expected: PASS — every test, including all of `test_auth_dependencies.py`.

- [ ] **Step 10: Lint and commit**

```bash
make lint
git add src/api/auth.py src/api/dependencies.py src/api/routes src/api/app.py tests/conftest.py tests/unit/api/test_auth_dependencies.py
git commit -m "feat(auth): add current_user, require_admin, the audit helper and /me"
```

---

### Task 7: The admin routes

**Files:**
- Create: `src/api/routes/admin.py`
- Modify: `src/api/routes/__init__.py`
- Modify: `src/api/app.py`
- Test: `tests/unit/api/test_admin_routes.py`

**Interfaces:**
- Consumes: `api.auth.{CurrentUser, AdminUser, record_admin_action}` and `api.routes.me.router` (Task 6), `api.dependencies.{SessionDep, SettingsDep}`, `api.errors.{ApiError, USER_NOT_FOUND, ADMIN_SELF_MODIFICATION, ADMIN_LAST_ACTIVE}`
- Produces: `api.routes.admin.router`, `active_admins_besides`, and the response models `AdminUserResponse`, `AdminUserUpdate`, `AdminActionResponse`

`src/api/routes/me.py` already exists — Task 6 created it so that its own tests had
something to call. This task adds `/admin/*` only.

- [ ] **Step 1: Write the failing test**

Create `tests/unit/api/test_admin_routes.py`:

```python
# /tests/unit/api/test_admin_routes.py
"""/me and /admin/*.

The two 409s are the interesting cases: both guard the same failure, an
administrator locking the system out of itself.
"""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from conftest import BOOTSTRAP_ADMIN_EMAIL, auth_header
from models.admin_action import AdminAction, AdminActionType
from models.user import User, UserRole


@pytest.fixture
async def admin_headers(client: AsyncClient) -> dict[str, str]:
    """Sign the bootstrap admin in once so the row exists."""
    headers = auth_header(BOOTSTRAP_ADMIN_EMAIL)
    await client.get("/me", headers=headers)
    return headers


@pytest.fixture
async def a_user(client: AsyncClient, session: AsyncSession) -> User:
    await client.get("/me", headers=auth_header("subject@example.com"))
    user = await session.scalar(select(User).where(User.email == "subject@example.com"))
    assert user is not None
    return user


# ── the admin guard over HTTP ─────────────────────────────────────────────────


async def test_a_plain_user_cannot_reach_an_admin_route(client: AsyncClient) -> None:
    response = await client.get("/admin/users", headers=auth_header("plain@example.com"))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "AUTH_FORBIDDEN"


async def test_an_unauthenticated_caller_gets_401_not_403(client: AsyncClient) -> None:
    """The order matters: identity is established before permission, so a caller with
    no token is told to sign in rather than told they lack a role."""
    response = await client.get("/admin/users")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "AUTH_MISSING_TOKEN"


# ── GET /admin/users ──────────────────────────────────────────────────────────


async def test_admin_users_lists_everyone(
    client: AsyncClient, admin_headers: dict[str, str], a_user: User
) -> None:
    body = (await client.get("/admin/users", headers=admin_headers)).json()
    emails = {row["email"] for row in body}
    assert {BOOTSTRAP_ADMIN_EMAIL, "subject@example.com"} <= emails


async def test_admin_users_can_be_searched_by_email(
    client: AsyncClient, admin_headers: dict[str, str], a_user: User
) -> None:
    body = (await client.get("/admin/users?query=subject", headers=admin_headers)).json()
    assert [row["email"] for row in body] == ["subject@example.com"]


# ── PATCH /admin/users/{id} ───────────────────────────────────────────────────


async def test_promoting_a_user_changes_the_role_and_writes_an_audit_row(
    client: AsyncClient, admin_headers: dict[str, str], a_user: User, session: AsyncSession
) -> None:
    response = await client.patch(
        f"/admin/users/{a_user.id}", headers=admin_headers, json={"role": "admin"}
    )
    assert response.status_code == 200
    assert response.json()["role"] == "admin"

    row = await session.scalar(select(AdminAction))
    assert row is not None
    assert row.action is AdminActionType.CHANGE_ROLE
    assert row.target_id == a_user.id
    assert row.detail_json == {"from": "user", "to": "admin"}


async def test_deactivating_a_user_writes_its_own_action(
    client: AsyncClient, admin_headers: dict[str, str], a_user: User, session: AsyncSession
) -> None:
    await client.patch(
        f"/admin/users/{a_user.id}", headers=admin_headers, json={"is_active": False}
    )
    row = await session.scalar(select(AdminAction))
    assert row is not None
    assert row.action is AdminActionType.DEACTIVATE_USER


async def test_reactivating_a_user_writes_its_own_action(
    client: AsyncClient, admin_headers: dict[str, str], a_user: User, session: AsyncSession
) -> None:
    a_user.is_active = False
    await session.commit()

    await client.patch(
        f"/admin/users/{a_user.id}", headers=admin_headers, json={"is_active": True}
    )
    row = await session.scalar(select(AdminAction))
    assert row is not None
    assert row.action is AdminActionType.REACTIVATE_USER


async def test_an_admin_cannot_modify_themselves(
    client: AsyncClient, admin_headers: dict[str, str], session: AsyncSession
) -> None:
    """The first half of the lockout guard: an admin cannot demote or disable
    themselves out of the system."""
    admin = await session.scalar(select(User).where(User.email == BOOTSTRAP_ADMIN_EMAIL))
    assert admin is not None

    response = await client.patch(
        f"/admin/users/{admin.id}", headers=admin_headers, json={"role": "user"}
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "ADMIN_SELF_MODIFICATION"


async def test_an_unknown_user_is_404(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    response = await client.patch(
        f"/admin/users/{uuid.uuid4()}", headers=admin_headers, json={"role": "admin"}
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "USER_NOT_FOUND"


async def test_an_empty_patch_is_rejected(
    client: AsyncClient, admin_headers: dict[str, str], a_user: User
) -> None:
    response = await client.patch(f"/admin/users/{a_user.id}", headers=admin_headers, json={})
    assert response.status_code == 422


async def test_the_last_active_admin_cannot_be_demoted(session: AsyncSession) -> None:
    """The second half of the lockout guard, tested at the function it lives in.

    It cannot currently be reached over HTTP — ADMIN_SELF_MODIFICATION is checked
    first, so the acting admin is always a second active admin and one always
    remains. It is implemented anyway: it is what stops a future relaxation of the
    self-modification rule from locking every admin out of the system.
    """
    from api.routes.admin import active_admins_besides

    only = User(firebase_uid="uid-only", email="only@example.com", role=UserRole.ADMIN)
    session.add(only)
    await session.commit()

    assert await active_admins_besides(session, only.id) == 0

    second = User(firebase_uid="uid-2", email="second@example.com", role=UserRole.ADMIN)
    session.add(second)
    await session.commit()

    assert await active_admins_besides(session, only.id) == 1


async def test_an_inactive_admin_does_not_count_as_a_remaining_admin(
    session: AsyncSession,
) -> None:
    only = User(firebase_uid="uid-only", email="only@example.com", role=UserRole.ADMIN)
    disabled = User(
        firebase_uid="uid-d",
        email="disabled@example.com",
        role=UserRole.ADMIN,
        is_active=False,
    )
    session.add_all([only, disabled])
    await session.commit()

    from api.routes.admin import active_admins_besides

    assert await active_admins_besides(session, only.id) == 0


# ── GET /admin/audit ──────────────────────────────────────────────────────────


async def test_the_audit_log_is_readable(
    client: AsyncClient, admin_headers: dict[str, str], a_user: User
) -> None:
    await client.patch(
        f"/admin/users/{a_user.id}", headers=admin_headers, json={"role": "admin"}
    )
    body = (await client.get("/admin/audit", headers=admin_headers)).json()
    assert len(body) == 1
    assert body[0]["action"] == "change_role"
    assert body[0]["target_id"] == str(a_user.id)


async def test_the_audit_log_can_be_filtered_by_target(
    client: AsyncClient, admin_headers: dict[str, str], a_user: User
) -> None:
    await client.patch(
        f"/admin/users/{a_user.id}", headers=admin_headers, json={"role": "admin"}
    )
    body = (
        await client.get(f"/admin/audit?target_id={uuid.uuid4()}", headers=admin_headers)
    ).json()
    assert body == []


async def test_a_plain_user_cannot_read_the_audit_log(client: AsyncClient) -> None:
    response = await client.get("/admin/audit", headers=auth_header("nosy@example.com"))
    assert response.status_code == 403
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `cd src && uv run pytest -c pyproject.toml ../tests/unit/api/test_admin_routes.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'api.routes.admin'`

- [ ] **Step 3: Implement `src/api/routes/admin.py`**

```python
# /src/api/routes/admin.py

import uuid
from datetime import datetime

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.auth import AdminUser, record_admin_action
from api.dependencies import SessionDep, SettingsDep
from api.errors import (
    ADMIN_LAST_ACTIVE,
    ADMIN_SELF_MODIFICATION,
    USER_NOT_FOUND,
    ApiError,
    ErrorResponse,
)
from models.admin_action import AdminAction, AdminActionTarget, AdminActionType
from models.user import User, UserRole

router = APIRouter(prefix="/admin", tags=["admin"])

ADMIN_RESPONSES = {403: {"model": ErrorResponse}}


class AdminUserResponse(BaseModel):
    """Notebook and spend totals belong on this model per the API contract and land
    with Phase 2, when notebooks and llm_calls exist."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    display_name: str | None
    role: UserRole
    is_active: bool
    auth_providers: list[str]
    created_at: datetime
    last_seen_at: datetime | None


class AdminUserUpdate(BaseModel):
    role: UserRole | None = None
    is_active: bool | None = None

    @model_validator(mode="after")
    def _at_least_one_field(self) -> "AdminUserUpdate":
        if self.role is None and self.is_active is None:
            raise ValueError("provide at least one of 'role' or 'is_active'")
        return self


class AdminActionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    admin_user_id: uuid.UUID
    action: AdminActionType
    target_type: AdminActionTarget
    target_id: uuid.UUID
    target_owner_id: uuid.UUID | None
    detail_json: dict | None
    created_at: datetime


async def active_admins_besides(session: AsyncSession, user_id: uuid.UUID) -> int:
    """How many active administrators would remain if `user_id` stopped being one."""
    return await session.scalar(
        select(func.count())
        .select_from(User)
        .where(User.role == UserRole.ADMIN, User.is_active.is_(True), User.id != user_id)
    )


@router.get(
    "/users",
    response_model=list[AdminUserResponse],
    responses=ADMIN_RESPONSES,
    summary="List users",
)
async def list_users(
    admin: AdminUser,
    session: SessionDep,
    query: str | None = Query(None, description="Case-insensitive email substring"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> list[User]:
    statement = select(User).order_by(User.created_at.desc()).limit(limit).offset(offset)
    if query:
        statement = statement.where(User.email.ilike(f"%{query}%"))
    return list(await session.scalars(statement))


@router.patch(
    "/users/{user_id}",
    response_model=AdminUserResponse,
    responses={
        403: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
    },
    summary="Change a user's role or active state",
)
async def update_user(
    user_id: uuid.UUID,
    payload: AdminUserUpdate,
    admin: AdminUser,
    session: SessionDep,
    settings: SettingsDep,
) -> User:
    """Both 409s guard the same failure: an administrator locking the system out of
    itself."""
    target = await session.get(User, user_id)
    if target is None:
        raise ApiError(404, USER_NOT_FOUND, "No such user.")

    if target.id == admin.id:
        raise ApiError(
            409,
            ADMIN_SELF_MODIFICATION,
            "An administrator cannot change their own role or active state.",
        )

    new_role = payload.role if payload.role is not None else target.role
    new_active = payload.is_active if payload.is_active is not None else target.is_active

    losing_an_admin = target.role is UserRole.ADMIN and target.is_active and not (
        new_role is UserRole.ADMIN and new_active
    )
    # Belt and braces: the self-modification check above means the acting admin is
    # always another active admin, so this cannot fire today. It is what stops a
    # future relaxation of that rule from locking everyone out.
    if losing_an_admin and not await active_admins_besides(session, target.id):
        raise ApiError(
            409, ADMIN_LAST_ACTIVE, "The last active administrator cannot be removed."
        )

    if payload.role is not None and payload.role is not target.role:
        await record_admin_action(
            session,
            settings,
            admin=admin,
            action=AdminActionType.CHANGE_ROLE,
            target_type=AdminActionTarget.USER,
            target_id=target.id,
            target_owner_id=target.id,
            detail={"from": target.role.value, "to": payload.role.value},
        )
        target.role = payload.role

    if payload.is_active is not None and payload.is_active is not target.is_active:
        await record_admin_action(
            session,
            settings,
            admin=admin,
            action=(
                AdminActionType.REACTIVATE_USER
                if payload.is_active
                else AdminActionType.DEACTIVATE_USER
            ),
            target_type=AdminActionTarget.USER,
            target_id=target.id,
            target_owner_id=target.id,
        )
        target.is_active = payload.is_active

    await session.commit()
    return target


@router.get(
    "/audit",
    response_model=list[AdminActionResponse],
    responses=ADMIN_RESPONSES,
    summary="The admin action log",
)
async def list_audit(
    admin: AdminUser,
    session: SessionDep,
    admin_user_id: uuid.UUID | None = None,
    target_type: AdminActionTarget | None = None,
    target_id: uuid.UUID | None = None,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> list[AdminAction]:
    """Newest first, and filterable by the only two questions an audit log is asked:
    what did this admin do, and who touched this resource."""
    statement = (
        select(AdminAction).order_by(AdminAction.created_at.desc()).limit(limit).offset(offset)
    )
    if admin_user_id is not None:
        statement = statement.where(AdminAction.admin_user_id == admin_user_id)
    if target_type is not None:
        statement = statement.where(AdminAction.target_type == target_type)
    if target_id is not None:
        statement = statement.where(AdminAction.target_id == target_id)
    return list(await session.scalars(statement))
```

- [ ] **Step 4: Register the router**

Replace `src/api/routes/__init__.py`:

```python
# /src/api/routes/__init__.py

from api.routes import admin, health, me

__all__ = ["admin", "health", "me"]
```

In `src/api/app.py`, change the routes import to `from api.routes import admin, health, me`
and add below `app.include_router(me.router)`:

```python
    app.include_router(admin.router)
```

- [ ] **Step 5: Run the whole auth suite**

Run: `cd src && uv run pytest -c pyproject.toml ../tests/unit -v`
Expected: PASS — every test in `test_config_auth.py`, `test_user.py`, `test_identity.py`, `test_errors.py`, `test_auth_dependencies.py` and `test_admin_routes.py`

- [ ] **Step 6: Lint and commit**

```bash
make lint
git add src/api/routes tests/unit/api/test_admin_routes.py src/api/app.py
git commit -m "feat(auth): add the admin user and audit routes"
```

---

### Task 8: Integration pass against real Postgres

**Files:**
- Create: `tests/integration/test_auth_postgres.py`
- Modify: `README.md`

**Interfaces:**
- Consumes: everything from Tasks 1–7
- Produces: nothing new — this task proves the SQLite-backed unit tests did not paper over a Postgres-only behavior

- [ ] **Step 1: Write the test**

Create `tests/integration/test_auth_postgres.py`:

```python
# /tests/integration/test_auth_postgres.py
"""Auth against the real database.

The unit suite runs on SQLite so a clean checkout needs no Docker. Three things
SQLite cannot stand in for are checked here: the JSONB column, the native ENUM
type, and the unique-violation race that just-in-time provisioning is written to
survive. Run `make up && make migrate` first; without Postgres the file skips.
"""

import asyncio
import socket
import uuid

import pytest
from sqlalchemy import delete, select

from config import get_settings
from models.admin_action import AdminAction
from models.user import User, UserRole
from services.database import Database


def _reachable(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


@pytest.fixture
async def database():
    settings = get_settings().database
    if not _reachable(settings.host, settings.port):
        pytest.skip(f"No Postgres reachable at {settings.host}:{settings.port}")
    async with Database(settings) as db:
        yield db
        # These tests write real rows into the dev database. Clean up after, and in
        # this order — admin_actions.admin_user_id is ON DELETE RESTRICT.
        async with db.session() as session:
            await session.execute(
                delete(AdminAction).where(
                    AdminAction.detail_json["marker"].astext == "integration-test"
                )
            )
            await session.execute(delete(User).where(User.email.like("%@it.invalid")))
            await session.commit()


async def test_jsonb_and_the_enum_round_trip(database) -> None:
    email = f"{uuid.uuid4().hex}@it.invalid"
    async with database.session() as session:
        session.add(
            User(
                firebase_uid=f"uid-{email}",
                email=email,
                role=UserRole.ADMIN,
                auth_providers=["github.com", "google.com"],
            )
        )
        await session.commit()

    async with database.session() as session:
        user = await session.scalar(select(User).where(User.email == email))

    assert user is not None
    assert user.role is UserRole.ADMIN
    assert user.auth_providers == ["github.com", "google.com"]


async def test_a_jsonb_containment_query_works(database) -> None:
    """The column really is JSONB, not TEXT holding JSON — a TEXT column would make
    this query fail rather than return nothing."""
    email = f"{uuid.uuid4().hex}@it.invalid"
    async with database.session() as session:
        session.add(
            User(firebase_uid=f"uid-{email}", email=email, auth_providers=["google.com"])
        )
        await session.commit()

        found = await session.scalar(
            select(User).where(
                User.auth_providers.contains(["google.com"]), User.email == email
            )
        )
    assert found is not None


async def test_concurrent_first_requests_produce_one_user(database) -> None:
    """The provisioning race, run for real. Postgres is what actually raises the
    unique violation this code path exists to absorb."""
    from api.auth import _load_or_provision
    from config import AuthSettings, Settings
    from services.identity import VerifiedIdentity

    email = f"{uuid.uuid4().hex}@it.invalid"
    identity = VerifiedIdentity(provider_uid=f"uid-{email}", email=email, providers=["dev"])
    settings = Settings(_env_file=None, environment="test", auth=AuthSettings(provider="dev"))

    async def provision() -> uuid.UUID:
        async with database.session() as session:
            user = await _load_or_provision(session, identity, settings)
            return user.id

    ids = await asyncio.gather(*(provision() for _ in range(5)))

    assert len(set(ids)) == 1
    async with database.session() as session:
        rows = list(await session.scalars(select(User).where(User.email == email)))
    assert len(rows) == 1


async def test_an_admin_with_a_trail_cannot_be_deleted(database) -> None:
    """ON DELETE RESTRICT: the trail outlives the convenience of deleting an account."""
    from sqlalchemy.exc import IntegrityError

    from models.admin_action import AdminActionTarget, AdminActionType

    email = f"{uuid.uuid4().hex}@it.invalid"
    async with database.session() as session:
        admin = User(firebase_uid=f"uid-{email}", email=email, role=UserRole.ADMIN)
        session.add(admin)
        await session.commit()
        session.add(
            AdminAction(
                admin_user_id=admin.id,
                action=AdminActionType.READ_NOTEBOOK,
                target_type=AdminActionTarget.NOTEBOOK,
                target_id=uuid.uuid4(),
                detail_json={"marker": "integration-test"},
            )
        )
        await session.commit()

        with pytest.raises(IntegrityError):
            await session.execute(delete(User).where(User.id == admin.id))
            await session.commit()
        await session.rollback()
```

- [ ] **Step 2: Run it**

```bash
make up && make migrate
cd src && uv run pytest -c pyproject.toml ../tests/integration/test_auth_postgres.py -v
```
Expected: PASS, 4 tests

- [ ] **Step 3: Run everything**

```bash
make lint && make test
```
Expected: the whole suite green. Integration tests skip if the stack is down; they must not skip here.

- [ ] **Step 4: Update the README**

In the `Roadmap`/status area, record that identity landed. Add a short subsection under `Running it`:

```markdown
### Signing in

Identity is delegated to Firebase Authentication — there is no `/auth/login`,
no `/auth/callback` and no password anywhere in this codebase. The API reads a
`Authorization: Bearer <firebase_id_token>` header, verifies it against Google's
public certificates, and decides permission from `users.role` in PostgreSQL.

For local development you need none of that. `src/.env.example` ships with
`WORKBOOKLM_AUTH__ENABLED=false`, which runs every request as a synthetic local
admin. Set `WORKBOOKLM_AUTH__PROVIDER=dev` instead to exercise the real request
path with fake tokens:

```bash
curl -H 'Authorization: Bearer dev:you@example.com' http://localhost:8000/me
```

Both settings are refused at startup when `WORKBOOKLM_ENVIRONMENT=prod`.
```

- [ ] **Step 5: Commit**

```bash
git add tests/integration/test_auth_postgres.py README.md
git commit -m "test(auth): verify identity against real Postgres"
```

---

## Self-Review

**Spec coverage:**

| Spec section | Task |
|---|---|
| §3.1 Firebase, not hand-rolled | 4 — no login route, no password column anywhere |
| §3.2 Role in Postgres, not custom claims | 2 (`users.role`), 6 (read per request) |
| §3.3 Ownership at the notebook boundary | **Deferred** — see Scope |
| §3.4 404 not 403 | **Deferred** — needs `notebooks` |
| §3.5 Admin is a superuser, every cross-user action logged | 2, 6 (`record_admin_action`), 7 |
| §3.6 Verifier is an interface | 4 |
| §4.1 `users` | 2, 3 |
| §4.2 `admin_actions` | 2, 3 |
| §4.3 `notebooks.user_id`, `llm_calls.user_id` | **Deferred** |
| §5.1 Verification, no network in steady state, `check_revoked` off | 4 |
| §5.2 JIT provisioning + bootstrap admin | 6 |
| §5.3 `current_user`, `require_admin`, `last_seen` throttle | 6 |
| §5.3 `owned_notebook` | **Deferred** |
| §5.4 Error contract | 5 (codes), 6 (raised), tested in 6 |
| §6 `/me` | 6 |
| §6 `/admin/users`, `PATCH`, `/admin/audit`, the two 409s | 7 |
| §6 `/admin/notebooks`, `/admin/usage` | **Deferred** |
| §7 Configuration + production refusal | 1 |
| §8 Module placement | matches exactly; `api/errors.py` is the one addition, and the error contract needs it |
| §9 Testing | 2, 4, 6, 7 (unit), 3, 8 (integration) |
| §11 Rollout steps 1–3 | Tasks 1–7 |

**Placeholder scan:** none. Every step carries the code it asks for.

**Type consistency:** `VerifiedIdentity.provider_uid` maps to `User.firebase_uid` at the two call sites in `api/auth.py` (`_select_by_uid`, `_provision`) — the names differ deliberately, the model column keeps the spec's name and the identity object stays provider-agnostic. `record_admin_action` is keyword-only after `session, settings` and is called that way in Task 6's tests and Task 7's route. `active_admins_besides` is defined in `api/routes/admin.py` and imported under that name in Task 7's test. `enum_values` and `JSON_LIST` are defined in `models/user.py` and imported from there by `models/admin_action.py`.
