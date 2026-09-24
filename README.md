# WorkbookLM

A NotebookLM-style RAG system built for retrieval quality you can measure, and answers you can trace back to the exact passage they came from.

Create a notebook, fill it with documents (PDFs, web pages, plain text, or sources found through web search), and ask questions in natural language. Every factual claim in an answer carries a citation to its source passage — and claims that cannot be traced to a source are flagged rather than passed through silently.

> **Status: Phases 1–4 largely built, Phase 5 half-built.** Ingestion (PDF, text/Markdown, web pages), hybrid retrieval, cited and verified streaming answers, answer retry and question editing as conversation branches, per-call cost accounting, Phoenix tracing, the admin API, and a Next.js test client all run today — see [Running it](#running-it). Still missing: a reranker, notebook summaries, deep search, the LLM-as-judge half of the eval framework, real sign-in on the web client, and deployment packaging. [docs/TODOS.md](docs/TODOS.md) tracks the gap item by item.

---

## What makes this different from a RAG demo

Four commitments drive most of the design. Each one costs something, and each one is defended in the docs.

**Grounding is a data structure, not a prompt instruction.** "Cite your sources" in a system prompt is a request. Here, citation is a schema the model must fill, and an independent verification stage checks each claim against the chunk it points at before the answer is finalized. Any future evidence source must return *chunks*, never facts — which is why the planned knowledge-graph layer returns chunks rather than triples.

**Retrieval quality is a number, not an opinion.** The eval framework is a first-class module: a stratified dataset, bootstrap confidence intervals on paired deltas, and regression gates whose verdict is the exit status of `make compare` — with an LLM-as-judge protocol and calibration designed for the answer-quality half, which is not built yet. Ground truth is anchored to character spans rather than chunk IDs, so labels survive a change of chunking strategy — the comparison the eval set exists to make.

**The retrieval engine has no idea it's behind a web server.** `src/rag/` imports no web framework, touches no database, and reads no files from storage. The eval harness, a CLI script, and an API route all call the same code the same way, so an offline quality number describes production behavior rather than approximating it.

**Ingest and query never compromise for each other.** Parsing a 50MB PDF and embedding 800 chunks must not stall a chat request, so ingestion runs asynchronously in a worker with durable job state, retries, and per-source status. A failed ingestion has an error message and a retry button instead of being silently empty.

---

## Architecture at a glance

```mermaid
graph TB
    FE[Web client<br/>Next.js · React · Tailwind]

    API[API Service<br/>FastAPI]
    WORKER[Worker Service<br/>ARQ]

    PG[(PostgreSQL<br/>application state)]
    QDR[(Qdrant<br/>vectors + chunk text)]
    REDIS[(Redis<br/>job queue + chat streams)]
    PHX[(Phoenix<br/>traces)]
    OBJ[(Object Storage<br/>original files)]
    NEO[(Neo4j — Phase 8<br/>knowledge graph)]

    FE -->|REST + SSE<br/>via Next.js proxy| API

    API -->|read / write| PG
    API -->|search| QDR
    API -->|enqueue| REDIS
    API -->|store original| OBJ

    REDIS -->|dequeue| WORKER
    WORKER -->|update status| PG
    WORKER -->|read original| OBJ
    WORKER -->|upsert vectors| QDR

    API -.->|OTLP| PHX
    WORKER -.->|OTLP| PHX

    API -.->|traverse| NEO
    WORKER -.->|build| NEO

    style NEO stroke-dasharray: 5 5
```

Exactly one store is the source of truth for each kind of data. Qdrant, Redis, and Neo4j can all be wiped and rebuilt from PostgreSQL plus object storage — which is what makes re-chunking with a new strategy, or adding a graph layer, an ordinary operation instead of a migration.

**Query path:** `POST /chat` returns a thread id at once → a background run condenses the follow-up, rewrites it (HyDE or multi-query), runs hybrid dense + sparse search scoped to the notebook inside Qdrant, fuses with RRF (cross-encoder rerank is designed, not yet built) → one streamed generation whose `[n]` markers become citations → each claim verified against its chunk → every event written to a Redis Stream that the SSE endpoint replays, so a dropped connection resumes instead of losing the answer.

**Ingest path:** validate + hash + store original + enqueue (202, under a second) → worker loads, chunks by heading structure (PDF, web) or recursively (text), embeds dense + BM25 sparse, upserts to Qdrant with deterministic point ids → status transitions visible to the user throughout, one `ingestion_jobs` row per attempt.

---

## Documentation

The docs are the source of truth for the design. Read them in this order:

| Document | Question it answers |
|---|---|
| [proposal.md](docs/proposal.md) | Why build this, what's in scope, what it costs, when |
| [high-level-architecture.md](docs/high-level-architecture.md) | What are the parts and why this shape |
| [software-architecture.md](docs/software-architecture.md) | How the code is organized, and the one rule that must not break |
| [architecture.md](docs/architecture.md) | Exact schemas, API contracts, configuration, decision log |
| [design.md](docs/design.md) | Runtime behavior — use cases, sequences, state machines |
| [evaluation.md](docs/evaluation.md) | How quality is measured, and how much to trust the number |
| [hitl.md](docs/hitl.md) | Where humans sit inside the automation, and why |
| [TODOS.md](docs/TODOS.md) | What is designed but not yet built (Vietnamese) |

New here? Start with [high-level-architecture.md](docs/high-level-architecture.md) — it's written for a first read and points to detail from every section.

---

## Stack

| Layer | Choice | Rationale |
|---|---|---|
| API | FastAPI | Async-native, SSE, dependency injection, generated OpenAPI |
| Auth | Firebase Authentication | Social sign-in without building it. No password stored, no OAuth callback implemented, no login endpoint — the API verifies a signed token against cached public keys and reads the role from its own database |
| Retrieval pipeline | Plain async Python | Every stage is a config field, so eval can vary one at a time; LangGraph was planned and turned out unnecessary (D5, amended) |
| Vector store | Qdrant | Native hybrid dense + sparse search with payload filtering |
| Relational | PostgreSQL + SQLAlchemy (async) + Alembic | Durable state: users, notebooks, sources, ingestion attempts, the chat tree, the cost ledger, the audit log |
| Job queue · chat streams | ARQ · Redis Streams | ARQ is async-native with retry and backoff; a Stream per chat thread lets an answer outlive the connection that asked for it |
| Object storage | MinIO (dev) / S3 (prod) | Originals survive worker crashes; prod is a config change |
| Embeddings | Ollama (local) · OpenAI · Cloudflare Workers AI | One setting switches provider; Ollama by default for zero cost and no rate limits in development, Workers AI (`@cf/baai/bge-m3`) for a cheap hosted multilingual model |
| LLM | LangChain chat models behind one `LLMClient` | OpenAI or Ollama by configuration (`gemini` is declared but not wired). Every call is timed, priced and written to the `llm_calls` ledger |
| Reranker *(planned)* | Cohere Rerank or local bge | Highest-impact retrieval improvement still to build; the protocol exists, no implementation yet |
| Graph *(Phase 8)* | Neo4j 5 Community | Multi-hop traversal in Cypher plus GDS Leiden for global GraphRAG |
| Tracing | Arize Phoenix (OpenInference, OTLP) | One trace per answer or ingest, with no tracing code inside the engine; off by default |
| Frontend | Next.js 16 · React 19 · Tailwind 4 | A test client: notebooks, sources, streamed chat with branches, usage, admin pages. It calls the API through its own route-handler proxy |

Rationale for each choice, and the alternatives rejected, is in the decision log at [architecture.md §11](docs/architecture.md).

---

## Repository layout

```
src/                The Python project (pyproject.toml, uv venv, .env)
├── config.py       Pydantic Settings — the only place env vars are read
├── common/         logging · tracing (Phoenix) · pagination
├── models/         SQLAlchemy ORM: User, AdminAction, Notebook, Source, IngestionJob,
│                   ChatSession/Message/Answer/Citation, LlmCall
├── repo/           Queries over the models — flush, never commit
├── services/       database · storage · queue · identity · source intake
│   │               chat gateway (runner, Redis stream, answer engine)
│   └── llm/          the one door to a model: client, metered embeddings, pricing
├── rag/            ◆ THE ENGINE — zero web-framework imports
│   ├── ingestion/    loaders (PDF · web · text) · chunkers (structural · recursive)
│   ├── retrieval/    condense → rewrite → hybrid search → fuse → (rerank)
│   ├── generation/   LLM → [n] citations → verification · session titles
│   ├── graph/        ◇ Phase 8 — extract · resolve · store · retrieve
│   └── schemas.py    Pydantic I/O boundary
├── workers/        ARQ ingestion worker — the only place rag/ meets infrastructure on the write path
├── api/            Thin route handlers + DI wiring
│   └── auth.py       Every permission decision in the system, in one file
└── alembic/        Migrations

eval/               Measurement harness — run_eval, compare, latency, retrieval metrics
scripts/            query_cli · latency_cli · reembed_cli
tests/              unit (no dependencies, SQLite) · integration (skip when Docker is down)
web/                Next.js test client
docker/             Compose file for the dev stack, worker Dockerfile
docs/               Design documents; superpowers/ holds per-feature specs and plans
```

**The one rule:** `src/rag/` depends on nothing else in the project; everything else may depend on it. It takes plain Pydantic objects and returns plain Pydantic objects — the caller owns all infrastructure. Break this and the eval numbers stop describing the code the API runs.

---

## Roadmap

| Phase | Scope | Status |
|---|---|---|
| 1 | Infrastructure, DB models, storage, worker, loaders, chunkers, Qdrant upsert | ✅ Done — semantic chunker and OCR for scanned PDFs still open |
| 2 | Retrieval: condense, query rewrite, hybrid search, RRF fusion, rerank | 🔧 Mostly done — no reranker yet |
| 3 | Generation: citations, verification, SSE streaming | ✅ Done |
| 4 | FastAPI routes, notebook UI, chat, source panel | 🔧 Mostly done — summary and deep search not built |
| 5 | Eval framework: dataset, metrics, comparison tooling | 🔧 Retrieval half done — LLM-as-judge, faithfulness and the hard gates not built |
| 6 | Audio overview | ⬜ Stretch |
| 7 | Polish, deployment, writeup | ⬜ Planned — no API/web Dockerfiles, no CI |
| 7a | Auth: Firebase, `user`/`admin` roles, notebook ownership, admin console + audit log | 🔧 Backend and admin pages done — the web client still uses `dev:` tokens, no Firebase sign-in |
| 8 | Knowledge graph (Neo4j): extraction, communities, graph retrieval, multi-hop eval | ⬜ Future |
| 9 | Human-in-the-loop: feedback capture (9a, folds into Phase 5), promotion pipeline (9b), review queue (9c) | ⬜ Future |

Phase 8 is deliberately gated behind Phase 5: without a working eval framework there is no way to prove the graph layer earns its cost, and it ships with a stated kill criterion — if graph augmentation doesn't move multi-hop recall, it stays off by default and the negative result gets documented.

---

## Running it

Needs [Docker](https://docs.docker.com/get-docker/) and [uv](https://docs.astral.sh/uv/getting-started/installation/). Nothing else — no local Python, no manual `.env` editing.

```bash
git clone git@github.com:loozzi/workbooklm.git && cd workbooklm
make up        # create src/.env, install deps, start the stack, wait until healthy
make migrate   # apply database migrations
make test      # verify the whole thing
```

`make up` is safe to re-run: it copies `src/.env` from `src/.env.example` only when the file is missing, so your local edits are never overwritten. Change a port there and both the container and the application follow it — the compose file and `Settings` read the same file.

`make up` also builds and starts the ingestion worker as a container. Then start the API and the web client:

```bash
make api                          # http://localhost:8000 (OpenAPI at /docs)
curl -s localhost:8000/health     # per-dependency status, 503 if any is down
make web                          # http://localhost:3000 — needs `npm install` in web/ once
```

The API needs a chat model to answer: set `WORKBOOKLM_LLM__PROVIDER` (`openai` or `ollama`) and its key or base URL in `src/.env`. Without one it still boots and answers with a placeholder. With `WORKBOOKLM_AUTH__ENABLED=false` (the default) every request runs as a local admin; [web/README.md](web/README.md) shows how to switch between a user and an admin with `dev:` tokens.

### Make targets

| Target | Does |
|---|---|
| `make up` | Create `src/.env`, `uv sync`, start PostgreSQL, Redis, Qdrant, MinIO, Phoenix and the worker; waits for all healthchecks |
| `make down` | Stop the containers; volumes and data survive |
| `make migrate` | `alembic upgrade head` |
| `make revision name=<slug>` | Autogenerate a migration from the ORM models |
| `make test` | Run pytest; integration tests skip when the stack is down |
| `make lint` | Ruff across `src/`, `tests/`, `eval/`, `scripts/` |
| `make api` | Run the API with reload |
| `make worker` | Run the ingestion worker on the host |
| `make web` | Run the Next.js client on :3000 |
| `make eval` | Score the eval dataset: `make eval config=c.json out=r.json reingest=1` |
| `make compare base=a.json new=b.json` | Paired comparison with bootstrap CIs; exit status is the gate verdict |
| `make ps` · `make logs` · `make restart` | Compose status, logs, restart (`svc=qdrant` narrows to one) |
| `make clean` | Delete `__pycache__`, `.pytest_cache`, `.ruff_cache` |
| `make nuke` | Destroy containers **and volumes** — deletes local data, asks first |

Service consoles while the stack is up: Qdrant at `:6333/dashboard`, MinIO at `:9001` (`minioadmin` / `minioadmin`), Phoenix at `:6006` (traces appear once `WORKBOOKLM_TRACING__ENABLED=true`).

### Choosing an embedding provider

The dense embedder is switched by one line in `src/.env`. Every provider keeps its own credentials, so they can all stay filled in, and only `PROVIDER` decides which one is live:

```bash
WORKBOOKLM_EMBEDDING__PROVIDER=cloudflare     # ollama (default) | openai | cloudflare
WORKBOOKLM_EMBEDDING__MODEL=                  # blank → the provider's default model
WORKBOOKLM_EMBEDDING__DIMENSIONS=             # blank → looked up per (provider, model)

WORKBOOKLM_EMBEDDING__OLLAMA__BASE_URL=http://localhost:11434
WORKBOOKLM_EMBEDDING__OPENAI__API_KEY=
WORKBOOKLM_EMBEDDING__CLOUDFLARE__ACCOUNT_ID=
WORKBOOKLM_EMBEDDING__CLOUDFLARE__API_TOKEN=  # needs the "Workers AI: Read" permission
```

| Provider | Default model | Dimensions |
|---|---|---|
| `ollama` | `qwen3-embedding:0.6b` | 1024 |
| `openai` | `text-embedding-3-small` | 1536 |
| `cloudflare` | `@cf/baai/bge-m3` | 1024 |

Other known models and their widths are listed in `EMBEDDING_DIMENSIONS` in [src/config.py](src/config.py). A model that isn't listed there needs `DIMENSIONS` set explicitly, and the app refuses to boot without it rather than guessing. It also refuses to boot when `cloudflare` is selected without credentials.

**Switching model means re-embedding.** Vectors from two models can't be compared, even when they have the same width. Each notebook therefore gets one Qdrant collection per embedding (`notebook_<id>__<fingerprint>`). Right after a switch, retrieval sees an empty collection instead of the other model's vectors. To fill it:

```bash
# after editing src/.env, restart the worker and the API, then:
cd src && uv run python ../scripts/reembed_cli.py --dry-run   # list what would be re-ingested
cd src && uv run python ../scripts/reembed_cli.py             # re-enqueue every processed source
```

Collections from the previous embedding are kept, so switching back is instant. Deleting a notebook or a source removes every embedding's copy. Anything else that is stale can be dropped from the Qdrant dashboard. See [architecture.md D38](docs/architecture.md) for the reasoning.

> Upgrading from before per-embedding collections: the old `notebook_<id>` collections are no longer read. Run `reembed_cli.py` once.

---

## License

[MIT](LICENSE) © 2026 Nguyen Quang Thao
