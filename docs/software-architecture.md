# WorkbookLM — Software Architecture

> **Version:** 1.2
> **Author:** Nguyen Quang Thao
> **Date:** September 2026
> **Parent Document:** High-Level Architecture v1.0
> **Status:** Living Document

> **Changelog v1.2** — Planned agent answer engine (`architecture.md` D47, §5.7): a second `AnswerEngineProtocol` built with Deep Agents, where retrieval is one tool whose notebook scope is closed over. It appears in the layer table (§2.1), the module map (§3), the protocols (§4), the read path (§6.2), cost (§7.4), extension points (§9) and a new constraint 9 (§10).

> **Changelog v1.1** — Matched to the code: the `repo/` and `common/` layers, `services/llm/`, the chat gateway services and `web/` in the module map (§2.1, §3); the protocols that exist, and none that do not (§4 — no `ObjectStorageProtocol`, no `CompositeChunker`, no reranker yet); the retrieval pipeline is plain async code, not a LangGraph graph (§5, `architecture.md` D5); the read path goes through the chat gateway (§6.2); the `WORKBOOKLM_` prefix (§7.3); embeddings are in the cost ledger (§7.4).

---

## 1. Purpose & Audience

Written for a developer about to open the repository. It covers how the code is organized, which rules must not be broken, which abstractions carry the design, and where to plug in new work.

`high-level-architecture.md` explains the containers. This document goes one level in: what lives inside the API and worker containers, and why it is arranged that way. Exact schemas, endpoint payloads, and config keys are not repeated here — they live in `architecture.md`, and each section points there.

---

## 2. Layering & The Dependency Rule

The codebase has one architectural rule, and it is the rule everything else is built on:

> **`src/rag/` depends on nothing else in the project. Everything else may depend on it.**

*One named exception: `rag/` may import `src/services/llm/`, the LLM client every caller shares (§7.4, `architecture.md` D27). It is allowed only while that package stays a leaf.*

```mermaid
graph TB
    subgraph Entry Points
        API["src/api/<br/>FastAPI routes"]
        WRK["src/workers/<br/>ARQ tasks"]
        CLI["scripts/<br/>CLI tools"]
        EV["eval/<br/>measurement harness"]
    end

    subgraph Infrastructure
        SVC["src/services/<br/>database · storage · queue · identity<br/>sources · chat gateway · llm"]
        MOD["src/models/ + src/repo/<br/>SQLAlchemy ORM + queries"]
    end

    RAG["src/rag/<br/>◆ the engine<br/>loaders · chunkers · retrieval<br/>generation · verification"]

    API --> RAG
    API --> SVC
    API --> MOD
    WRK --> RAG
    WRK --> SVC
    WRK --> MOD
    CLI --> RAG
    EV --> RAG

    RAG -.->|never| SVC
    RAG -.->|never| MOD
    RAG -.->|never| API

    linkStyle 7,8,9 stroke:#c33,stroke-dasharray: 4 4
```

### 2.1 What each layer may import

| Layer | May import | Must never import |
|---|---|---|
| `src/rag/` | pydantic, langchain, qdrant_client, ollama, neo4j driver, stdlib | fastapi, sqlalchemy, and anything under `src/api`, `src/workers`, `src/services`, `src/models` |
| `src/models/` | sqlalchemy | `src/rag/`, `src/api/` |
| `src/repo/` | sqlalchemy, `src/models/`, `api.dependencies.SessionDep` (for its `Annotated` DI alias) | `src/rag/`, `src/api/routes` |
| `src/services/` | sqlalchemy, redis/arq, boto3, firebase-admin, `src/repo/`, `src/rag/` (the answer engine); `sources.py` also `api.dependencies`/`api.errors`, because intake raises the API's error codes | `src/api/routes` |
| `src/services/llm/` | langchain, tiktoken, `config.Settings` as an argument | everything else in the project — it is a leaf, because `rag/` imports it. Not `langgraph`/`langchain.agents` either |
| `src/services/agent_answers.py`, `src/agents/` *(D47, partly built)* | langgraph, `langchain.agents`, `src/rag/`, `src/services/llm/`, `src/common/tracing` | the only modules allowed `langgraph`/`langchain.agents`; `src/rag/` never imports them |
| `src/common/` | structlog, opentelemetry/phoenix, `config` | `src/rag/` must not import it |
| `src/api/` | `src/rag/`, `src/models/`, `src/repo/`, `src/services/`, `src/common/`, fastapi | `src/workers/` |
| `src/workers/` | `src/rag/`, `src/models/`, `src/repo/`, `src/services/`, `src/common/`, arq | `src/api/` |
| `eval/` | `src/rag/`, `src/services/llm/`, `config`, `common/tracing` | the API, the database |
| `scripts/` | `src/rag/` + `config`; the operational ones (`reembed_cli`, `latency_cli`) reach `repo/`/`services/` | — |

### 2.2 Why this rule and not layering by feature

The rule exists to make one thing possible: running the entire retrieval pipeline with no web server, no database, and no queue. That capability is what makes retrieval quality measurable — the eval harness exercises the same code the API exercises, so a precision@5 number produced offline describes production behavior rather than approximating it.

A second benefit falls out for free. Because `rag/` takes plain objects and returns plain objects, its tests need no fixtures beyond data, and swapping FastAPI for anything else would touch one directory.

**The line that decides where new data goes:** `rag/` may own *knowledge* stores — vectors, and in Phase 8 the graph — because their content is derived entirely from ingested documents. It may never own *application state* — notebooks, jobs, chat history, anything with a status or an owner. That belongs to PostgreSQL, behind `src/services/` and `src/models/`.

Authentication was the clean test of that line. Users, roles and the audit trail are application state, so they land in `models/`. Token verification is infrastructure — it turns a string into claims and knows nothing about this application — so it lands in `services/identity.py`, the same shape as `services/storage.py`. The permission *decision* is neither: it is business logic about who may do what, so it lives at the entry point in `api/auth.py`. `rag/` gained no import, no parameter, and no awareness that users exist.

Detail: `architecture.md` §3.1.

---

## 3. Module Map

```
src/
├── config.py          Pydantic Settings — the only place env vars are read
├── common/            logging.py · tracing.py (Phoenix, operation_span) · pagination.py
│
├── models/            SQLAlchemy ORM: User, AdminAction, Notebook, Source, IngestionJob,
│                        ChatSession/Message/Answer/Citation*, LlmCall
├── repo/              Queries over models/ — flush, never commit; scope arrives from api/auth.py
├── services/          Infra wrappers and the application services built on them
│                        database · storage · queue · identity
│                        sources.py (intake) · chat_stream/chat_runner/chat_answers (the gateway)
│                        rag_answers.py (the engine behind the gateway)
│                        agent_answers.py + agent/  ◇ planned (D47): the agent engine —
│                          tools (search_notebook → content + artifact of sources) ·
│                          citations (NumberedSource, CitationNumbering) · middleware · prompts
│   └── llm/             the only door to a model, shared with rag/ (D27):
│                          client · embeddings (metered) · factory · pricing · schemas · usage
│                          (+ callbacks: UsageCallbackHandler, planned D47)
│
├── rag/               ◆ THE ENGINE
│   ├── ingestion/       service.py orchestrates: load → chunk → embed → upsert
│   │   ├── loaders/       PDF · web · text (+ shared markdown parser)   (LoaderProtocol)
│   │   └── chunkers/      structural · recursive (+ table helper)        (ChunkerProtocol)
│   ├── retrieval/       pipeline.py: condense → rewrite → hybrid search → fuse → rerank → cut
│   │                      query_condenser · query_rewriter · vector_store · sparse_encoder
│   │                      embeddings · cloudflare_embeddings · reranker (protocol only)
│   ├── generation/      service.py → LLM → [n] markers → citations
│   │                      verifier.py · titler.py · prompts/   (summarizer.py planned)
│   ├── graph/           ◇ Phase 8 — extractor · resolver · store · retriever
│   └── schemas.py       Pydantic I/O boundary: Chunk, ScoredChunk, RetrievalResult, Citation…
│
├── workers/           ARQ tasks — the only place rag/ meets infrastructure on the write path
└── api/               Thin route handlers + dependencies.py (DI wiring, MANAGED_CLIENTS)
    └── auth.py          current_user · require_admin · owned_notebook · change_user — the
                         whole enforcement surface; no handler checks a role by hand

eval/                  run_eval · compare · latency · metrics/   (imports rag/ directly)
scripts/               query_cli · latency_cli · reembed_cli
web/                   Next.js test client; talks to the API through its own proxy (D43)
```

**Where the seams are:** `rag/schemas.py` is the contract between the engine and everyone else. `api/dependencies.py` is where concrete implementations get chosen and injected. `api/auth.py` is where every permission decision is made. `config.py` is the only module that reads the environment. If you find an env var read anywhere else, or a `user.role` comparison outside `api/auth.py`, that is a bug.

Detail: `architecture.md` §3.

---

## 4. Key Abstractions

These protocols carry the extensibility of the system. Each exists because something behind it was expected to change.

| Protocol | Contract | Implementations today | Why it's an interface |
|---|---|---|---|
| `LoaderProtocol` (+ `FetcherProtocol`) | `load(path, metadata) -> LoadedDocument`; `fetch(url)` for web | `PdfLoader`, `WebLoader`, `TextLoader` | New source types are the most likely feature request |
| `ChunkerProtocol` | `chunk(document, config) -> list[Chunk]` | `StructuralChunker` (pdf, web), `RecursiveChunker` (text, baseline); semantic planned | Chunking strategy is the highest-leverage retrieval variable; it must be swappable to be measurable |
| `QueryCondenserProtocol` | `acondense(query, history) -> str` | LLM condenser | A follow-up must stand alone before rewrite and rerank see it (D28) |
| `QueryRewriterProtocol` | `arewrite(query, strategy) -> list[str]` | HyDE / multi-query | Rewrite strategy is an eval variable |
| `RerankerProtocol` | `arerank(query, chunks, top_k) -> list[ScoredChunk]` | **none yet** — `rerank_strategy` must stay `"none"` | Cost/latency/quality tradeoff, decided per deployment |
| `UsageSink` | `record(LLMUsage) -> None` | `ListUsageSink` | Lets `LLMClient` and `MeteredEmbeddingService` report cost without knowing a database exists |
| `IdentityVerifier` | `verify(token) -> VerifiedIdentity` | Firebase, dev | Keeps the word "Firebase" inside one file. The dev variant is what lets the whole test suite and the CLIs run with no network and no Firebase project |
| `AnswerEngineProtocol` | `answer(...)` → event stream, `title(...)` | `RagAnswerEngine`, `PlaceholderAnswerEngine`; `AgentAnswerEngine` planned (D47) | The API boots and chats (with a placeholder) when no model can be built, and an agent can be added beside the RAG engine and chosen by `chat.engine`, with no change to the gateway |
| `GraphStoreProtocol` *(P8)* | `upsert_* · neighborhood · communities` | Neo4j | Keeps the engine free of Cypher specifics; makes the graph mockable in tests |

**Deliberately not a protocol:** object storage. `services/storage.py` is one boto3 class, because MinIO and S3 differ by an endpoint setting, not by behavior — an interface with one implementation is indirection without a second caller.

These are **structural** protocols (`typing.Protocol`), not abstract base classes. Implementations do not inherit from anything; they simply have the right shape. This keeps the concrete classes independent of the interface module and makes test doubles trivial — any object with the right methods works.

Detail: `architecture.md` §5, `design.md` §7.2 and §7.4.

---

## 5. Design Patterns in Use

| Pattern | Where | What it buys |
|---|---|---|
| **Strategy** | Loader, chunker, reranker selection | Behavior chosen at runtime from `source_type` and config, not from branching scattered through the pipeline |
| **Pipeline** | `RetrievalPipeline.aretrieve` — plain async, one helper per stage | Every stage is a `RetrievalConfig` field and is timed into `StageTimings`; Phoenix spans give per-step visibility. LangGraph was the original plan (`architecture.md` D5, amended) and was not needed |
| **Producer–consumer** | API enqueues, worker consumes; a chat run writes a Redis Stream, the SSE endpoint reads it | The sync/async split, and an answer that survives the client disconnecting (D35) |
| **Dependency injection** | `api/dependencies.py` | Route handlers receive constructed services; tests inject fakes without patching |
| **Configuration object** | `ChunkConfig`, `RetrievalConfig`, `GraphRetrievalConfig` | Tuning is data. An eval run sweeps configs; nothing branches on flags |
| **Idempotent upsert** | Deterministic UUID5 chunk and entity IDs | Re-ingestion overwrites in place instead of duplicating — the property that makes retries and rebuilds safe |

**The repository layer (`src/repo/`) earned its place later than planned.** The first version argued it away — SQLAlchemy's session already abstracts the database. It came back for two reasons that are not about abstraction: *scope* arrives from `api/auth.py` as a `Select`, so "which notebooks are mine" is decided in the one file that owns permission and the query code never compares a `user_id`; and every method **flushes but never commits**, so the handler commits once and a delete lands in the same transaction as its audit row. The tree walk of a branched conversation (`repo/chat.py`) and the usage reports (`repo/llm_calls.py`) are the other occupants — queries complex enough to want a name and a unit test.

---

## 6. Control Flow

### 6.1 Write path

```
route handler          validate → hash → store original → INSERT source → enqueue → 202
   │                   (fast, no parsing, no embedding)
   ▼
worker task            mark processing → download → CALL rag/ → mark processed
   │                   (owns all infrastructure: DB, storage, queue)
   ▼
rag/IngestionService   load → chunk → enrich metadata → embed → upsert
                       (owns no infrastructure: receives a path, returns a result)
```

The worker is the only place infrastructure and the engine meet on the write path. `IngestionService` receives a file path and metadata and returns a count — it does not know a database exists, which is why the same call can work from a CLI (`scripts/ingest_cli.py` is planned). The job row says `completed`; the source says `processed` — two words on purpose, so a log line is unambiguous.

### 6.2 Read path

```
POST /chat             insert question → ChatRunner.start(producer) → 202 {thread_id}
   │                   (the request ends; the run does not — D35)
   ▼
producer task          RetrievalPipeline.aretrieve()  → condense → rewrite → search → fuse → rerank
(services/)            GenerationService              → stream tokens → [n] → citations
                       persist answer + citations     → "answered"
                       CitationVerifier               → scored "citation" per claim
                       ledger rows                    → "done"
   │                   every event → XADD to the thread's Redis Stream
   ▼
GET /chat/threads/{id}/events   reads the stream as SSE; Last-Event-ID resumes
```

With `chat.engine = "agent"` (planned, D47) the first two lines of the producer become one agent run (`create_agent`): the model calls `search_notebook(query)` as many times as it needs (each call is a scoped `RetrievalPipeline.aretrieve`), and only its final turn is streamed as tokens. Each call returns its sources with its output (`ToolMessage.artifact`), and the engine collects them from the stream. Citations are then extracted by the same shared code against that collected list, and everything from "persist" down is unchanged. Detail: `architecture.md` §5.7.

Verification runs after generation and before the response is finalized. It is a distinct component rather than a prompt instruction, because the whole point is to check the model's work independently of the model.

Detail: `architecture.md` §9, `design.md` §5.1 and §5.3.

---

## 7. Cross-Cutting Models

### 7.1 Errors

The engine defines its own exception hierarchy rooted at `RAGError` — `LoaderError`, `ChunkerError`, `EmbeddingError`, `VectorStoreError`, `GenerationError`, `VerificationError`, and in Phase 8 `GraphError`. **It never raises HTTP exceptions**, because it does not know it is behind HTTP.

Translation happens at the edges: the API maps `RAGError` subtypes to status codes; the worker maps them to job and source status transitions. This is what lets the same failure be a `422` in one caller and a `retry_count += 1` in another.

Errors fall into three tiers with different handling: **user errors** return actionable 4xx, **transient infrastructure errors** retry with backoff, **fatal errors** mark the source failed with a stored message. Phase 8 adds a fourth behavior — graph read failures are logged and swallowed, because the query still succeeds without them.

### 7.2 Concurrency

Two OS processes sharing no memory, communicating only through Redis and PostgreSQL. Inside each, concurrency is asyncio: the API multiplexes requests on one event loop, the worker runs up to `max_jobs` concurrent tasks. All external I/O uses async clients, so a blocking call anywhere is a defect — it stalls every concurrent request in that process.

Phase 8 adds a second queue with lower concurrency for graph jobs, because LLM-bound extraction must not starve the ingestion a user is watching.

### 7.3 Configuration

One `Settings` class of nested groups, `WORKBOOKLM_` prefix, `__` as the nesting delimiter, frozen and read once. Provider choices (`llm.provider`, `embedding.provider`, `auth.provider`, `inference.rerank_strategy`) are config values that select an implementation in `dependencies.py` / `services/llm/factory.py` — never `if` statements inside business logic. Storage has no backend switch: MinIO vs S3 is `storage.endpoint`.

Detail: `architecture.md` §8.1–8.2, §7.2, `design.md` §14.

### 7.4 Cost

Every provider call in the system goes through one wrapper, `LLMClient` in `services/llm/`, which times the call, prices it from a versioned table in code, logs it, and hands an `LLMUsage` record to a `UsageSink`. One door means coverage is a structural property: a component cannot reach a model without being counted.

The wrapper lives in `services/llm/` and is shared by every caller, the engine included: `rag/` imports it directly, the one named exception to the dependency rule (§2, `architecture.md` D27). That is safe only while the package stays a leaf — no framework, no ORM, no other application package — because whatever it imports, `rag/` and `eval/` inherit. The sink keeps the rest of the rule intact: `LLMClient` produces usage records; it does not store them. The API route, the worker, and the eval harness each decide where those records go — the `llm_calls` table for the first two, a run result file for the third. This is the same shape as error translation in §7.1: the engine reports a fact, and the caller decides what that fact means in its context.

Scope today is chat calls plus embeddings: `MeteredEmbeddingService` records `embed_query` / `embed_verify` / `embed_documents` behind the same sink, wrapped per answer or per ingest attempt because the underlying `EmbeddingService` is shared per process (D42). Reranking is not metered — there is no reranker yet. The planned agent engine (D47) is the first caller whose chat model a harness holds rather than `LLMClient`. Its calls reach the same sink through `UsageCallbackHandler`, a run-config callback in `services/llm/` that shares `LLMClient`'s pricing and emit code, so it's still one ledger even though there are two ways into it.

Detail: `architecture.md` §8.3, §4.1.

---

### 7.5 Identity & Permission

Identity is delegated, permission is not. Firebase runs the sign-in flow in the browser and issues a short-lived signed token; the API verifies that signature locally against cached public keys and then reads the role from its own `users` table. Firebase answers *who is calling*; PostgreSQL answers *what they may do*. Neither store answers the other's question, which is why a demotion takes effect on the next request instead of when a token happens to expire.

Enforcement is three dependencies — `current_user`, `require_admin`, `owned_notebook` — and one foreign key, `notebooks.user_id`. That one column is enough because every other store is already scoped by `notebook_id`: the per-notebook Qdrant collection, the object-storage key prefix, every row in `sources`, `chat_sessions` and `llm_calls`, and every Phase 8 graph node. Establishing ownership of the notebook secures everything beneath it, so no query anywhere gained a user filter.

This is the same shape as §7.1 and §7.4. The engine reports facts and the caller decides what they mean; here the caller also decides whether there was going to be a call at all.

Detail: `architecture.md` §5.6, §8.5, D16–D20.

---

## 8. Testability

The dependency rule exists partly to make this table possible:

| Level | Scope | Needs |
|---|---|---|
| Unit — `rag/` | Chunkers, RRF fusion, verifier thresholds, prompt construction | Nothing. Deterministic input → deterministic output |
| Unit — `api/` | HTTP contracts | Mocked engine services via DI override |
| Unit — `api/auth.py` | The 401/403/404 matrix, admin bypass and its audit row, JIT provisioning, last-active-admin lockout | `DevIdentityVerifier` — no network, no Firebase project |
| Integration | Upload → queue → worker → Qdrant; query → cited answer | Docker services running |
| Integration — isolation | Two users see none of each other's notebooks, sources, chat, or spend | Docker services running |

Two properties make unit tests cheap: RRF fusion and chunking are **pure functions** over data, and every model call sits behind a protocol that a fake can satisfy. The expensive, nondeterministic parts — LLM output, embeddings — are exactly the parts behind interfaces.

Detail: `architecture.md` §8.4.

---

## 9. Extension Points

How to add the things most likely to be added.

| To add… | Do this | Do not |
|---|---|---|
| **A source type** (e.g. DOCX) | Implement `LoaderProtocol` in `rag/ingestion/loaders/`, register it in `IngestionService._select_loader`, extend the `source_type` enum + migration | Add parsing logic to the worker or a route |
| **A chunking strategy** | Implement `ChunkerProtocol`, wire into `_select_chunker`, then **measure it** against the baseline with the eval harness | Change the default before the eval says it's better |
| **A reranker** | Implement `RerankerProtocol`, select it from `inference.rerank_strategy`, construct it in `dependencies.py` and in `eval/` | Import the vendor SDK anywhere outside the implementation file |
| **An LLM provider** | Switching between built ones (`openai`, `ollama`) is `WORKBOOKLM_LLM__PROVIDER`. A new one is a branch in `services/llm/factory.py` plus a `pricing.py` row | Put provider quirks on `LLMClient`'s signature |
| **An embedding provider** | Add an `embedding.provider` value with its own credential block, plus rows in `DEFAULT_EMBEDDING_MODELS` / `EMBEDDING_DIMENSIONS`; re-embed with `scripts/reembed_cli.py` (D38) | Search one model's collection with another model's query vectors |
| **A retrieval mode** | Add a field to `RetrievalConfig` (+ `InferenceSettings`), add a stage helper in `pipeline.py` and time it | Branch inside route handlers |
| **A new candidate source** (the Phase 8 graph) | Return `list[ScoredChunk]` and let RRF fusion merge it in | Inject facts into the prompt directly — that bypasses citation verification |
| **An identity provider** (Auth0, Cognito) | Implement `IdentityVerifier`, add an `auth.provider` value, construct it in `build_identity_verifier` | Let the provider's vocabulary — claims, custom fields, SDK types — leak past that file |
| **A role** (e.g. `reviewer`) | Extend the `UserRole` enum + migration, add a dependency next to `require_admin` | Compare `user.role` inside a route handler. The check belongs in `api/auth.py` or it will be missing from the next route |
| **An agent tool** | A module-level tool in `agents/tools/` (as `search_notebook.py` does) that takes what it needs from `runtime: ToolRuntime[AgentContext]`, such as the search the engine has already scoped, and exposes only the arguments the model should choose. A new per-run value is a field on `AgentContext` (`agents/state.py`), bound to its scope by the engine, never a closure in the tool; read-only unless a decision record says otherwise | Give a tool a `notebook_id`, `source_ids` or `user_id` argument. The model — and any instruction inside a source — would then pick the scope |
| **Sharing a notebook** | A `notebook_members` join table, consulted inside `owned_notebook` | Add a second ownership check anywhere else — the boundary is the point |

Two general rules are doing the work in that table. **Anything that contributes evidence must contribute chunks** — the constraint that keeps grounding intact as the system grows, and the reason the graph layer required no changes to generation or verification. And **anything that decides permission lives in `api/auth.py`** — the constraint that keeps authorization from becoming twenty near-identical checks, one of which is wrong.

Detail: `architecture.md` §5.5, §5.6, `design.md` §7.4.

---

## 10. Architectural Constraints

Rules that should fail a build, not a review comment:

1. No import of `fastapi` or `sqlalchemy` under `src/rag/` — enforceable with an import-linter contract or a grep in CI. The same contract covers `src/services/llm/`, which `rag/` imports (D27): if that package gains either import, or any import from `api/`, `workers/`, `models/` or another `services/` module, the engine gains it too.
2. No environment variable read outside `config.py`.
3. No raw SQL; no string-interpolated Cypher — parameterized queries only.
4. Chunk point IDs must stay deterministic; changing the ID scheme is a breaking change to idempotency and to the Qdrant ↔ Neo4j join.
5. `rag/` functions accept and return types from `rag/schemas.py` — no ORM objects cross the boundary in either direction.
6. No comparison of `user.role` and no comparison of a `user_id` outside `src/api/auth.py` — greppable, and the thing that keeps constraint 7 checkable.
7. Every route except `/health` and `/live` declares one of the three auth dependencies. A route with none is a hole, not a public endpoint, and a test enumerates the app's routes to prove it.
8. Every Qdrant search filters on `notebook_id` inside the engine, on every leg including each RRF prefetch, and a source subset is a filter on the same query (D29). Retrieved results are never filtered in Python — post-filtering shrinks top-k without any signal. `tests/integration/test_notebook_scoping.py` fails if the notebook condition is dropped.

9. *(planned, D47)* No agent tool takes a scope argument (`notebook_id`, `source_ids`, `user_id`). Scope is closed over when the tool is built per answer, and a test asserts each tool's argument schema. It is constraint 8 restated for a caller that is a model.

Constraint 7 exists because the failure is silent: an unauthenticated route does not raise, log, or fail a test — it simply works for everyone. Enumerating routes is the only way that shows up before a user finds it.

Constraint 5 is the one most likely to erode: passing a `Source` ORM object into the engine is convenient and quietly couples the engine to the database. The mapping belongs in the caller.

---

## 11. Where to Read Next

| For… | Read |
|---|---|
| The container-level view and quality drivers | `high-level-architecture.md` |
| Full directory tree and dependency rule detail | `architecture.md` §3 |
| Table schemas, Qdrant payload, Neo4j graph model | `architecture.md` §4 |
| Protocol signatures and service internals | `architecture.md` §5 |
| Endpoints, payloads, SSE event formats | `architecture.md` §6 |
| Compose file and `Settings` fields | `architecture.md` §7 |
| Decision rationale (D1–D47) | `architecture.md` §11 |
| Auth, roles, and the ownership boundary | `architecture.md` §5.6 |
| Class diagrams | `design.md` §7 |
| Runtime sequences and state machines | `design.md` §4–5 |

---

*Structure is a claim about what will change. Where the code and this document disagree, treat it as a design question worth answering, not a typo worth patching.*
