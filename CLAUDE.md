# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

WorkbookLM — a NotebookLM-style RAG system. Of the 7-phase roadmap in [README.md](README.md)
(8–9 are future work), Phases 1–4 are largely built and Phase 5 is half built;
[docs/TODOS.md](docs/TODOS.md) lists what is designed but missing. In the code today:

- **Ingestion** — `rag/ingestion/` has PDF, text/Markdown and web loaders, `StructuralChunker`
  (pdf, web) and `RecursiveChunker` (text), and `IngestionService`, run by
  `workers/ingestion_worker.py`. `chunkers/semantic.py` is empty.
- **Retrieval** — `rag/retrieval/` has `EmbeddingService`, `VectorStore` (hybrid search + RRF),
  `SparseEncoder`, the LLM condenser and rewriter, and `RetrievalPipeline` (plain async, not
  LangGraph — D5 is amended). No reranker is implemented, so `rerank_strategy` must stay `"none"`.
- **Generation** — `rag/generation/` has `GenerationService` (one streamed provider call, `[n]`
  markers parsed back into citations), `CitationVerifier` and the session `titler`.
  `summarizer.py` and `api/routes/summary.py` are empty.
- **Chat** — a gateway (D35): `services/chat_runner.py` runs an answer as a task and publishes
  it to a Redis Stream per thread; `services/rag_answers.py` wires retrieval and generation behind
  it, and `api/app.py` falls back to `PlaceholderAnswerEngine` when no chat model can be built.
  A conversation is a tree (D40–D41): retry and edit create branches, `repo/chat.py` walks them.
- **API** — auth, `/me`, notebooks, sources (upload + add-url), chunks, chat, usage, `/health`,
  and `/admin/*`. Deep search is not built.
- **Eval** — `eval/` scores retrieval end to end (`run_eval.py` → result JSON, `compare.py` →
  paired bootstrap + §9 gates, `latency.py`); the judge metrics (`metrics/faithfulness.py`,
  `judge/`) are still unwritten.
- **Scripts** — `query_cli.py`, `latency_cli.py`, `reembed_cli.py`; `ingest_cli.py` and
  `seed_eval.py` are empty.
- **Web** — `web/` is a Next.js test client (its own `CLAUDE.md`/`AGENTS.md` apply there). It
  calls the API through `web/app/api/[...path]/route.ts` (D43) and has no real sign-in yet — the
  User ⇄ Admin switch swaps two `dev:` tokens (D44).

An empty file is a planned module, not a bug.

## Commands

Everything Python lives in `src/` (that is where `pyproject.toml` and the uv venv are); `tests/`,
`eval/`, `scripts/` and `ruff.toml` sit at the repo root. `make help` lists all targets.

```bash
make up            # create src/.env, uv sync, start Postgres/Redis/Qdrant/MinIO/Phoenix + worker container, wait for healthchecks
make migrate       # alembic upgrade head
make test          # full suite
make lint          # ruff over src/, tests/, eval/, scripts/
make api           # uvicorn on http://localhost:8000 (reload when WORKBOOKLM_DEBUG=true)
make revision name=add_notebooks   # autogenerate a migration from the ORM models
make down          # stop containers, keep volumes;  make nuke destroys volumes too
make worker        # ingestion worker on the host (make up also starts one as a container)
make web           # Next.js client on http://localhost:3000 (cd web && npm install, once)
make eval          # score the eval dataset;  make compare base=a.json new=b.json gates it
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
`models/` — with one named exception, `services/llm/`, the shared LLM client (see Key seams). It takes plain Pydantic objects from `rag/schemas.py` and returns them; the caller owns
all infrastructure. This is what lets `eval/`, `scripts/` and an API route exercise the identical
retrieval code, so an offline quality number describes production. `rag/` meets infrastructure
only in its callers — `workers/` on the write path, `services/rag_answers.py` on the read path. Never pass an ORM object across the `rag/` boundary — map it in the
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
8. Every Qdrant search filters on `notebook_id` inside Qdrant — every leg, each RRF prefetch
   included — and `source_ids` narrows the same query (`VectorStore._scope_filter`, D29). Never
   filter retrieved chunks in Python: it breaks top-k silently. Reads by point ID follow the
   same rule — `VectorStore.get_chunks` scrolls with the scope filter plus a `HasIdCondition`,
   never `retrieve(ids)` checked afterwards. Points are stamped with
   `notebook_id` at upsert; ones ingested before that stamp existed match nothing until re-ingested.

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
- `src/models/source.py` — `SourceType`, `EXTENSION_TO_SOURCE_TYPE` (whose keys *are* the set of
  uploadable formats) and `SourceStatus`, whose terminal success state is `processed`; `completed`
  belongs to jobs, and keeping the two words apart is what makes a log line unambiguous. Uploads and
  URLs share this one table: a web source's `filename` is the URL, its `content_hash` is the SHA-256
  of the **normalized URL** rather than of any content, and its `storage_key` is reserved at submit
  and written by the worker after the fetch. `POST /notebooks/{id}/add-url` is the submission path
  (architecture.md D22–D24 has the reasoning; `/sources` stays multipart-only).
- `src/rag/ingestion/loaders/web_loader.py` — `fetch()` has three interchangeable methods,
  `manual` (httpx, the default) / `crawl4ai` (headless browser) / `jina` (third-party reader),
  and `load()` parses whatever was archived. Adding a method is a branch in `fetch()` plus an
  enum member, never a new loader class — the loader still returns one `LoadedDocument`, and
  the guards (address blocklist, size cap, redirect cap) must apply to every method (D25).
- `src/services/llm/` — the one door to a chat model (`architecture.md` §8.3, D27): `LLMClient`
  times, prices and records every call into an injected `UsageSink`, through `ainvoke` or
  `astream` — a caller that needs tokens must not hold the chat model itself, or its call leaves
  no ledger row. Provider quirks (OpenAI's `stream_usage`, Ollama's `num_predict`) live in
  `factory.py`, never on the wrapper's signature. A model missing from `pricing.py` records
  `cost_usd=None`, which reads as "unpriced" rather than as free — add the row, do not guess. It is shared by `api/`,
  `workers/`, `eval/` **and `rag/`** — the only `services/` package `rag/` may import. The exception
  holds only while the package stays a leaf: no FastAPI, no SQLAlchemy, no import from `api/`,
  `workers/`, `models/` or another `services/` module, and no `get_settings()` call (taking a
  `Settings` argument is fine). Whatever it imports, `rag/` and therefore `eval/` import too. Inside
  `rag/`, take the client as a constructor argument rather than building it, so tests pass a fake.
- `src/config.py` `EmbeddingSettings` + `rag/retrieval/embeddings.py` — the dense embedder
  is switched by `WORKBOOKLM_EMBEDDING__PROVIDER` alone (`ollama`/`openai`/`cloudflare`):
  each provider has its own credential block, and a blank `MODEL`/`DIMENSIONS` resolves from
  `DEFAULT_EMBEDDING_MODELS` / `EMBEDDING_DIMENSIONS`. `VectorStore` names collections
  `notebook_<id>__<embedding_fingerprint>`, so a new embedding starts on an empty collection
  (re-embed with `scripts/reembed_cli.py`) instead of searching another model's vectors (D38).
  Deletes reach every embedding's collection; reads and writes only the live one.
- `src/services/llm/embeddings.py` — `MeteredEmbeddingService`, the embedding twin of
  `LLMClient` (D42): one `LLMUsage` per `aembed`/`abatch_embed` under `embed_query` /
  `embed_verify` / `embed_documents`, input tokens counted locally. Never give
  `EmbeddingService` a sink — it is shared per process; wrap it per answer
  (`RagAnswerEngine`) or per ingest attempt (the worker passes the wrapper to
  `IngestionService.ingest(embedding_service=...)`), and the worker writes the rows.
- `src/common/tracing.py` — the only module that turns tracing on, and the twin of
  `common/logging.py`: the entry point calls `configure_tracing`, `rag/` never imports it.
  OpenInference instruments `langchain_core` globally, so every LLM and embedding call is
  traced with **no change inside `rag/`** (D36) — never add a tracer argument or a decorator
  there. `operation_span` is the one span per unit of work that groups those calls into a
  single trace (`chat.answer` in `ChatRunner._run`, `ingest.source` in the worker); it is a
  no-op when tracing is off and works in both `with` and `async with`. Phoenix's endpoint and
  key are passed from `Settings`, never read by `phoenix.otel` from its own env vars.
  Embeddings and Qdrant are not LangChain calls, so the entry points hand `rag/` a
  `TracedEmbeddingService` / `TracedVectorStore` instead — same methods, one span each — and
  `LLMClient` names every LLM span after its `operation`. `current_span()` lets the producer
  put the question and the answer on the `chat.answer` root. API and worker export to one
  Phoenix project (`workbooklm.service` tells them apart); eval keeps its own (D39).
  `ChatRunner` wraps each answer in `trace_session(session_id, user_id)`, which stamps
  OpenInference's `session.id`/`user.id` on every span of it, so Phoenix's Sessions view shows
  a chat session as one conversation.
- `src/services/identity.py` — the word "Firebase" stays in this file. `DevIdentityVerifier` accepts
  `dev:<email>` (and `dev-expired:<email>` to test the refresh path), which is what keeps the suite
  and CLIs free of a network and a Firebase project.

### Interfaces are `typing.Protocol`

Written today: `LoaderProtocol` (`rag/ingestion/loaders/base.py`), `ChunkerProtocol`
(`rag/ingestion/chunkers/base.py`), `RerankerProtocol` (`rag/retrieval/reranker.py`),
`QueryCondenserProtocol` (`rag/retrieval/query_condenser.py`),
`QueryRewriterProtocol` (`rag/retrieval/query_rewriter.py`), `IdentityVerifier`
(`services/identity.py`), `UsageSink` (`services/llm/usage.py`) and `AnswerEngineProtocol`
(`services/chat_answers.py`). There is **no** `ObjectStorageProtocol`
— object storage is one concrete boto3 class (`services/storage.py`), because MinIO and S3 differ by
an endpoint setting rather than by behavior.

Structural, not ABCs — a test double is any object with the right shape. Naming the protocol as a
base class (as `PdfLoader` does) is allowed and makes an unimplemented method fail at instantiation,
but nothing depends on it, and it does not check that your signature still matches. Adding a source
type, chunker, reranker or identity provider means an implementation plus a line in the
selector/`dependencies.py`, never a branch in a route handler.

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
- Queries live in `src/repo/`. Every method flushes and never commits — the handler commits once,
  so a write and its `admin_actions` row land in one transaction — and "which rows are mine"
  arrives as a `Select` built in `api/auth.py` — the repo never decides ownership itself.
- Review autogenerated migrations before committing — `src/alembic/versions/` is excluded from ruff.

## Conventions

- Every file starts with a `# /path/from/repo/root.py` comment.
- Comments explain *why*, especially why an alternative was rejected. Match that density — this
  codebase is unusually commented on purpose.
- ruff: line length 100, py313, `E,F,I,UP,B,SIM`, first-party
  `api common config eval models rag repo services` (`workers` is missing from that list in
  `ruff.toml`, so its imports currently sort as third-party).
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
