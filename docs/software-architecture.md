# WorkbookLM — Software Architecture

> **Version:** 1.0
> **Author:** Nguyen Quang Thao
> **Date:** August 2026
> **Parent Document:** High-Level Architecture v1.0
> **Status:** Living Document

---

## 1. Purpose & Audience

Written for a developer about to open the repository. It covers how the code is organized, which rules must not be broken, which abstractions carry the design, and where to plug in new work.

`high-level-architecture.md` explains the containers. This document goes one level in: what lives inside the API and worker containers, and why it is arranged that way. Exact schemas, endpoint payloads, and config keys are not repeated here — they live in `architecture.md`, and each section points there.

---

## 2. Layering & The Dependency Rule

The codebase has one architectural rule, and it is the rule everything else is built on:

> **`src/rag/` depends on nothing else in the project. Everything else may depend on it.**

```mermaid
graph TB
    subgraph Entry Points
        API["src/api/<br/>FastAPI routes"]
        WRK["src/workers/<br/>ARQ tasks"]
        CLI["scripts/<br/>CLI tools"]
        EV["eval/<br/>measurement harness"]
    end

    subgraph Infrastructure
        SVC["src/services/<br/>database · storage · queue"]
        MOD["src/models/<br/>SQLAlchemy ORM"]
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
| `src/services/` | sqlalchemy, redis/arq, minio/boto3 | `src/rag/`, `src/api/` |
| `src/api/` | `src/rag/`, `src/models/`, `src/services/`, fastapi | `src/workers/` |
| `src/workers/` | `src/rag/`, `src/models/`, `src/services/`, arq | `src/api/` |
| `eval/`, `scripts/` | `src/rag/` only | everything else |

### 2.2 Why this rule and not layering by feature

The rule exists to make one thing possible: running the entire retrieval pipeline with no web server, no database, and no queue. That capability is what makes retrieval quality measurable — the eval harness exercises the same code the API exercises, so a precision@5 number produced offline describes production behavior rather than approximating it.

A second benefit falls out for free. Because `rag/` takes plain objects and returns plain objects, its tests need no fixtures beyond data, and swapping FastAPI for anything else would touch one directory.

**The line that decides where new data goes:** `rag/` may own *knowledge* stores — vectors, and in Phase 8 the graph — because their content is derived entirely from ingested documents. It may never own *application state* — notebooks, jobs, chat history, anything with a status or an owner. That belongs to PostgreSQL, behind `src/services/` and `src/models/`.

Detail: `architecture.md` §3.1.

---

## 3. Module Map

```
src/
├── config.py          Pydantic Settings — the only place env vars are read
│
├── models/            SQLAlchemy ORM: Notebook, Source, IngestionJob, Chat*
├── services/          Thin infra wrappers, no business logic
│                        database.py · storage.py · queue.py
│
├── rag/               ◆ THE ENGINE
│   ├── ingestion/       service.py orchestrates: load → chunk → embed → upsert
│   │   ├── loaders/       PDF · web · text        (LoaderProtocol)
│   │   └── chunkers/      structural · recursive · table · semantic (ChunkerProtocol)
│   ├── retrieval/       pipeline.py: rewrite → hybrid search → fuse → rerank
│   │                      query_rewriter · hybrid_search · reranker · embeddings
│   ├── generation/      service.py → LLM → structured citations
│   │                      verifier.py · summarizer.py · prompts/
│   ├── llm/             the only door to a provider: client.py · pricing.py · schemas.py
│   ├── graph/           ◇ Phase 8 — extractor · resolver · store · retriever
│   └── schemas.py       Pydantic I/O boundary: Chunk, ScoredChunk, CitedAnswer…
│
├── workers/           ARQ tasks — the only place rag/ meets infrastructure
└── api/               Thin route handlers + dependencies.py (DI wiring)
```

**Where the seams are:** `rag/schemas.py` is the contract between the engine and everyone else. `api/dependencies.py` is where concrete implementations get chosen and injected. `config.py` is the only module that reads the environment. If you find an env var read anywhere else, that is a bug.

Detail: `architecture.md` §3.

---

## 4. Key Abstractions

Six protocols carry the extensibility of the system. Each exists because something behind it was expected to change.

| Protocol | Contract | Implementations | Why it's an interface |
|---|---|---|---|
| `LoaderProtocol` | `load(path, metadata) -> LoadedDocument` | PDF, web, text | New source types are the most likely feature request |
| `ChunkerProtocol` | `chunk(document, config) -> list[Chunk]` | structural, recursive, table, semantic, composite | Chunking strategy is the highest-leverage retrieval variable; it must be swappable to be measurable |
| `RerankerProtocol` | `rerank(query, chunks, top_k) -> list[ScoredChunk]` | Cohere (cloud), bge (local) | Cost/latency/quality tradeoff, decided per deployment |
| `ObjectStorageProtocol` | `upload · download · delete · delete_prefix` | MinIO, S3, filesystem | Dev/prod parity without code changes |
| `GraphStoreProtocol` *(P8)* | `upsert_* · neighborhood · communities` | Neo4j | Keeps the engine free of Cypher specifics; makes the graph mockable in tests |
| `UsageSink` | `record(LLMUsage) -> None` | in-memory list (default), eval collector, null | Lets `rag/` report what every LLM call cost without knowing that a database exists |

These are **structural** protocols (`typing.Protocol`), not abstract base classes. Implementations do not inherit from anything; they simply have the right shape. This keeps the concrete classes independent of the interface module and makes test doubles trivial — any object with the right methods works.

Detail: `architecture.md` §5, `design.md` §7.2 and §7.4.

---

## 5. Design Patterns in Use

| Pattern | Where | What it buys |
|---|---|---|
| **Strategy** | Loader, chunker, reranker selection | Behavior chosen at runtime from `source_type` and config, not from branching scattered through the pipeline |
| **Composite** | `CompositeChunker` | A PDF with tables is chunked structurally *and* table-wise; the caller sees one chunker |
| **Pipeline / state machine** | `RetrievalPipeline` as a LangGraph `StateGraph` | Named nodes and edges, conditional routing (skip rerank when candidates are few), inspectable state at each step |
| **Producer–consumer** | API enqueues, worker consumes | The sync/async split, made concrete |
| **Dependency injection** | `api/dependencies.py` | Route handlers receive constructed services; tests inject fakes without patching |
| **Configuration object** | `ChunkConfig`, `RetrievalConfig`, `GraphRetrievalConfig` | Tuning is data. An eval run sweeps configs; nothing branches on flags |
| **Idempotent upsert** | Deterministic UUID5 chunk and entity IDs | Re-ingestion overwrites in place instead of duplicating — the property that makes retries and rebuilds safe |

**A pattern deliberately not used: the repository pattern.** SQLAlchemy's async session already abstracts the database, and `rag/` never touches it anyway. A repository layer would add indirection between route handlers and queries with nothing behind it.

---

## 6. Control Flow

### 6.1 Write path

```
route handler          validate → hash → store original → INSERT source → enqueue → 202
   │                   (fast, no parsing, no embedding)
   ▼
worker task            mark processing → download → CALL rag/ → mark completed
   │                   (owns all infrastructure: DB, storage, queue)
   ▼
rag/IngestionService   load → chunk → enrich metadata → embed → upsert
                       (owns no infrastructure: receives a path, returns a result)
```

The worker is the only place infrastructure and the engine meet. `IngestionService` receives a file path and metadata and returns a count — it does not know a database exists, which is why the same call works from `scripts/ingest_cli.py`.

### 6.2 Read path

```
route handler → RetrievalPipeline.retrieve()  → rewrite → search → fuse → rerank
              → GenerationService.generate()  → stream tokens → parse citations
              → CitationVerifier.verify()     → confirm each claim against its chunk
              → persist message               → SSE done
```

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

One `Settings` class, `WLM_` prefix, read once. Provider choices (`llm_provider`, `reranker_provider`, `storage_backend`) are config values that select an implementation in `dependencies.py` — never `if` statements inside business logic.

Detail: `architecture.md` §8.1–8.2, §7.2, `design.md` §14.

### 7.4 Cost

Every provider call in the system goes through one wrapper, `rag/llm/client.py`, which times the call, prices it from a versioned table in code, logs it, and hands an `LLMUsage` record to a `UsageSink`. One door means coverage is a structural property: a component cannot reach a model without being counted.

The sink exists because of the dependency rule. `rag/` produces usage records; it does not store them. The API route, the worker, and the eval harness each decide where those records go — the `llm_calls` table for the first two, a run result file for the third. This is the same shape as error translation in §7.1: the engine reports a fact, and the caller decides what that fact means in its context.

Scope today is text generation only. Embeddings and reranking run locally and cost nothing; when they stop being free they become additional operations behind the same interface.

Detail: `architecture.md` §8.3, §4.1.

---

## 8. Testability

The dependency rule exists partly to make this table possible:

| Level | Scope | Needs |
|---|---|---|
| Unit — `rag/` | Chunkers, RRF fusion, verifier thresholds, prompt construction | Nothing. Deterministic input → deterministic output |
| Unit — `api/` | HTTP contracts | Mocked engine services via DI override |
| Integration | Upload → queue → worker → Qdrant; query → cited answer | Docker services running |

Two properties make unit tests cheap: RRF fusion and chunking are **pure functions** over data, and every model call sits behind a protocol that a fake can satisfy. The expensive, nondeterministic parts — LLM output, embeddings — are exactly the parts behind interfaces.

Detail: `architecture.md` §8.4.

---

## 9. Extension Points

How to add the things most likely to be added.

| To add… | Do this | Do not |
|---|---|---|
| **A source type** (e.g. DOCX) | Implement `LoaderProtocol` in `rag/ingestion/loaders/`, register it in `IngestionService._select_loader`, extend the `source_type` enum + migration | Add parsing logic to the worker or a route |
| **A chunking strategy** | Implement `ChunkerProtocol`, wire into `_select_chunker`, then **measure it** against the baseline with the eval harness | Change the default before the eval says it's better |
| **A reranker** | Implement `RerankerProtocol`, add a `reranker_provider` value, construct it in `dependencies.py` | Import the vendor SDK anywhere outside the implementation file |
| **An LLM provider** | Change `llm_provider` config | Write code |
| **A retrieval mode** | Add a field to `RetrievalConfig`, add a node to the LangGraph pipeline | Branch inside route handlers |
| **A new candidate source** (the Phase 8 graph) | Return `list[ScoredChunk]` and let RRF fusion merge it in | Inject facts into the prompt directly — that bypasses citation verification |

The last row is the general rule: **anything that contributes evidence must contribute chunks.** That single constraint is what keeps grounding intact as the system grows, and it is why the graph layer required no changes to generation or verification.

Detail: `architecture.md` §5.5, `design.md` §7.4.

---

## 10. Architectural Constraints

Rules that should fail a build, not a review comment:

1. No import of `fastapi` or `sqlalchemy` under `src/rag/` — enforceable with an import-linter contract or a grep in CI.
2. No environment variable read outside `config.py`.
3. No raw SQL; no string-interpolated Cypher — parameterized queries only.
4. Chunk point IDs must stay deterministic; changing the ID scheme is a breaking change to idempotency and to the Qdrant ↔ Neo4j join.
5. `rag/` functions accept and return types from `rag/schemas.py` — no ORM objects cross the boundary in either direction.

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
| Decision rationale (D1–D13) | `architecture.md` §11 |
| Class diagrams | `design.md` §7 |
| Runtime sequences and state machines | `design.md` §4–5 |

---

*Structure is a claim about what will change. Where the code and this document disagree, treat it as a design question worth answering, not a typo worth patching.*
