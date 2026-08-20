# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

WorkbookLM — a NotebookLM-style RAG system. Phase 1 of 9 (see the roadmap in [README.md](README.md)):
infrastructure, config, storage, migrations, auth and `/health` are implemented; most of `src/rag/`,
`eval/` and `scripts/` are empty placeholder files waiting on later phases. An empty file there is a
planned module, not a bug.

## Commands

Everything Python lives in `src/` (that is where `pyproject.toml` and the uv venv are); `tests/`,
`eval/`, `scripts/` and `ruff.toml` sit at the repo root. `make help` lists all targets.

```bash
make up            # create src/.env, uv sync, start Postgres/Redis/Qdrant/MinIO, wait for healthchecks
make migrate       # alembic upgrade head
make test          # full suite
make lint          # ruff over src/, tests/, eval/, scripts/
make api           # uvicorn on http://localhost:8000 (reload when WORKBOOKLM_DEBUG=true)
make revision name=add_notebooks   # autogenerate a migration from the ORM models
make down          # stop containers, keep volumes;  make nuke destroys volumes too
```

**Single test file — the `-c` flag is required:**

```bash
cd src && uv run pytest -c pyproject.toml ../tests/unit/api/test_errors.py -v
```

`pytest.ini_options` lives in `src/pyproject.toml` with `pythonpath = ["."]` and
`testpaths = ["../tests"]`. Passing a `../tests/...` path makes pytest derive its rootdir from the
repo root, where there is no config, so `pythonpath` is lost and imports of `api`/`config`/`models`
fail. `-c pyproject.toml` pins the config back. Bare `cd src && uv run pytest` works because
`testpaths` supplies the path.

Integration tests under `tests/integration/` `pytest.skip` the whole file when their dependency is
unreachable, so the suite passes on a clean checkout with Docker down. Never make them fail instead.

## Architecture

Read [docs/software-architecture.md](docs/software-architecture.md) before non-trivial changes;
[docs/architecture.md](docs/architecture.md) has exact schemas, API contracts and the decision log.
The docs are the design's source of truth and are ahead of the code.

### The dependency rule

> `src/rag/` depends on nothing else in the project. Everything else may depend on it.

`rag/` imports no `fastapi`, no `sqlalchemy`, and nothing from `api/`, `workers/`, `services/` or
`models/`. It takes plain Pydantic objects from `rag/schemas.py` and returns them; the caller owns
all infrastructure. This is what lets `eval/`, `scripts/` and an API route exercise the identical
retrieval code, so an offline quality number describes production. `workers/` is the only place
`rag/` meets infrastructure. Never pass an ORM object across the `rag/` boundary — map it in the
caller.

The line for new data: `rag/` may own *knowledge* stores (vectors, later the graph) because their
content derives from ingested documents. It may never own *application state* — anything with a
status or an owner belongs to Postgres behind `models/` + `services/`.

### Enforced constraints

These are rules, not preferences (`docs/software-architecture.md` §10):

1. No `fastapi`/`sqlalchemy` import under `src/rag/`.
2. No environment variable read outside `src/config.py`. `Settings` is the single reader; handlers
   get it via `SettingsDep`, never by calling `get_settings()` directly (`create_app()` takes
   injected settings and the cached global would disagree with the clients lifespan opened).
3. No raw SQL, no string-interpolated Cypher — parameterized only.
4. Chunk point IDs stay deterministic; changing the scheme breaks idempotency.
5. `rag/` accepts and returns `rag/schemas.py` types only.
6. **No `user.role` comparison and no `user_id` comparison outside `src/api/auth.py`.** Adding a
   role means a new dependency next to `require_admin`; sharing a notebook means a join table
   consulted inside `owned_notebook`. Both are greppable checks.
7. Every route except `/health` and `/live` declares one of the auth dependencies (`CurrentUser`,
   `AdminUser`, `OwnedNotebook`). An unauthenticated route fails silently — it just works for
   everyone — so this is the one thing to double-check when adding a router.

### Key seams

- `src/config.py` — nested Pydantic Settings, `WORKBOOKLM_` prefix, `__` nesting delimiter, frozen.
  Model validators refuse to boot on unsafe production config (auth disabled or `provider=dev` when
  `environment=prod`; Firebase without a project id).
- `src/api/dependencies.py` — DI wiring plus `MANAGED_CLIENTS`, the name→`app.state` map. Any client
  with `connect`/`close`/`ping` registered there is opened by lifespan, closed on shutdown and
  probed by `/health` — one registration, not three edits.
- `src/api/app.py` lifespan — a dependency unreachable at startup is logged and the app boots
  anyway; `/health` retries `connect()` per probe so a late dependency recovers on its own.
- `src/api/auth.py` — the entire permission surface: `current_user` (verify → JIT-provision →
  reject disabled), `require_admin`, `owned_notebook`, and `record_admin_action`, which deliberately
  writes nothing when an admin acts on their own data.
- `src/api/errors.py` — every 4xx is `{"error": {"code", "message"}}` via `ApiError`, never
  `HTTPException`. Clients branch on the code (`AUTH_TOKEN_EXPIRED` → refresh and retry;
  `AUTH_INVALID_TOKEN` → sign out), so add a constant rather than reusing a near-match.
- `src/services/identity.py` — the word "Firebase" stays in this file. `DevIdentityVerifier` accepts
  `dev:<email>` (and `dev-expired:<email>` to test the refresh path), which is what keeps the suite
  and CLIs free of a network and a Firebase project.

### Interfaces are `typing.Protocol`

`LoaderProtocol`, `ChunkerProtocol`, `RerankerProtocol`, `ObjectStorageProtocol`, `IdentityVerifier`,
`UsageSink`. Structural, not ABCs — implementations inherit nothing and test doubles are any object
with the right shape. Adding a source type, chunker, reranker or identity provider means an
implementation plus a line in the selector/`dependencies.py`, never a branch in a route handler.

## Database

- Add a model → **import it in `src/models/__init__.py`**. Alembic diffs `Base.metadata`; a model
  nobody imports reads as "drop this table" in the generated migration.
- `env.py` takes the DSN from `Settings`, never `alembic.ini`, and runs autogenerate with
  `compare_type` and `compare_server_default` on.
- `models/base.py` fixes the constraint naming convention, so every migration is reversible.
- Models must render on both Postgres and SQLite — JSON via `.with_variant(JSONB, "postgresql")`,
  UUIDs via SQLAlchemy's dialect-aware `Uuid`. The unit suite runs on in-memory SQLite
  (`tests/conftest.py`) so it needs no Docker; Postgres-only behavior belongs in
  `tests/integration/`.
- Review autogenerated migrations before committing — `src/alembic/versions/` is excluded from ruff.

## Conventions

- Every file starts with a `# /path/from/repo/root.py` comment.
- Comments explain *why*, especially why an alternative was rejected. Match that density — this
  codebase is unusually commented on purpose.
- ruff: line length 100, py313, `E,F,I,UP,B,SIM`, first-party `api config eval models rag services`.
- Commits: Conventional Commits with a scope — `feat(auth):`, `fix(auth):`, `docs:`. Work happens on
  `feature/*` branches merged to `main` by PR.
- Plans and specs from the superpowers workflow live in `docs/superpowers/plans/` and
  `docs/superpowers/specs/`; the plan for a module is worth reading before extending it.

## Local auth

`WORKBOOKLM_AUTH__ENABLED=false` (the `.env.example` default) runs every request as a synthetic
local **admin**, so the stack works with no Firebase project. Tests instead use
`provider="dev"` with `Authorization: Bearer dev:<email>` (helpers in `tests/conftest.py`).
Emails in `WORKBOOKLM_AUTH__BOOTSTRAP_ADMIN_EMAILS` are provisioned as admin on first sign-in —
there is no registration endpoint and no seed script; a user comes into existence on their first
authenticated request.
