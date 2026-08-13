# WorkbookLM — High-Level Architecture

> **Version:** 1.0
> **Author:** Nguyen Quang Thao
> **Date:** August 2026
> **Status:** Living Document

---

## 1. Purpose & Audience

This is the **entry point** to WorkbookLM's architecture. It answers three questions and stops: what are the moving parts, why are they split that way, and what quality goals drove the split.

Written for someone seeing the system for the first time — a technical interviewer, a hiring manager, a potential collaborator. It contains no schemas, no API contracts, and no code. Every section ends with a pointer to where the detail lives.

**Position in the document set:**

| Document | Question It Answers |
|---|---|
| `proposal.md` | Why build this, what's in scope, what it costs, when |
| **`high-level-architecture.md`** ← you are here | What are the parts and why this shape |
| `software-architecture.md` | How the code is organized inside those parts |
| `architecture.md` | Exact schemas, contracts, configuration |
| `design.md` | Runtime behavior — use cases, sequences, state machines |

---

## 2. What the System Does

A user creates a **notebook**, fills it with documents (PDFs, web pages, plain text, or sources discovered through web search), and then asks questions in natural language. Answers come back grounded: every factual claim carries a citation back to the exact passage it came from, and claims that cannot be traced to a source are flagged rather than passed through silently.

Two flows dominate everything in this document:

- **Ingest** — accept a document, make it searchable. Slow, tolerant of latency, must not lose data.
- **Query** — turn a question into a cited answer. Fast, latency-critical, must not fabricate.

These two flows have opposite requirements. Nearly every structural decision below follows from refusing to compromise between them.

---

## 3. Architectural Drivers

The quality attributes that actually shaped the structure, in priority order:

| # | Driver | Structural Consequence |
|---|---|---|
| 1 | **Groundedness** — an answer must be traceable to source text, or be marked untrustworthy | Retrieval returns text chunks with provenance metadata, never summaries or facts; a verification stage sits between generation and the user |
| 2 | **Measurability** — retrieval quality must be a number, not an opinion | The retrieval engine runs headless, with no web server, so an eval harness can drive it directly |
| 3 | **Responsiveness under slow work** — a 50MB PDF must not block a chat request | Ingestion is asynchronous and durable; query is synchronous and inline |
| 4 | **Durability of user input** — an accepted upload is never lost to a crash | Original files are stored before processing; jobs are persisted with retry state |
| 5 | **Swappability** — embedding model, LLM provider, and reranker must change without a rewrite | Every external model sits behind an interface; provider choice is configuration |
| 6 | **Evolvability** — a major capability (knowledge graph) must be addable without restructuring | The retrieval pipeline accepts candidates from pluggable sources |

Detail: `proposal.md` §10 (non-functional requirements) and §12 (risks).

---

## 4. Level 1 — System Context

```mermaid
graph TB
    USER((End User<br/>researcher · student · analyst))

    SYS[WorkbookLM<br/>Notebook-scoped RAG system]

    OL[Ollama<br/>local embeddings]
    LLM[LLM Provider<br/>OpenAI · Anthropic · Ollama]
    RR[Reranker<br/>Cohere · local bge]
    WS[Web Search API<br/>source discovery]

    USER -->|documents, URLs, questions| SYS
    SYS -->|cited answers, summaries,<br/>source status| USER

    SYS <-->|text to embed / vectors| OL
    SYS <-->|prompts / completions| LLM
    SYS <-->|query + chunks / scores| RR
    SYS <-->|search query / results| WS
```

**Four external dependencies, all of them models or search.** There is no external auth provider, no payment system, no third-party data store. The system is deliberately self-contained: everything except inference can run on one machine via Docker Compose.

Every external dependency is optional or substitutable. Ollama can be replaced by a hosted embedding API, the LLM provider is configuration, reranking can run locally, and web search only affects one optional feature.

Detail: `architecture.md` §2.

---

## 5. Level 2 — Containers

```mermaid
graph TB
    FE[Frontend<br/>React · Vite · Tailwind]

    API[API Service<br/>FastAPI · uvicorn]
    WORKER[Worker Service<br/>ARQ process]

    PG[(PostgreSQL<br/>application state)]
    QDR[(Qdrant<br/>vectors + chunk text)]
    REDIS[(Redis<br/>job queue + cache)]
    OBJ[(Object Storage<br/>MinIO / S3<br/>original files)]
    NEO[(Neo4j — Phase 8<br/>knowledge graph)]

    FE -->|REST + SSE| API

    API -->|read / write| PG
    API -->|search| QDR
    API -->|enqueue| REDIS
    API -->|store original| OBJ

    REDIS -->|dequeue| WORKER
    WORKER -->|update status| PG
    WORKER -->|read original| OBJ
    WORKER -->|upsert vectors| QDR

    API -.->|traverse| NEO
    WORKER -.->|build| NEO

    style NEO stroke-dasharray: 5 5
```

### 5.1 Container Responsibilities

| Container | Owns | Explicitly Does Not |
|---|---|---|
| **Frontend** | Notebook workspace, chat, source panel, status polling | Any retrieval or business logic |
| **API Service** | HTTP contracts, validation, auth boundary, orchestrating a query end to end | Long-running work — it accepts and delegates |
| **Worker Service** | Ingestion jobs: parse, chunk, embed, index, retry | Serving requests; it has no HTTP surface |
| **PostgreSQL** | Notebooks, sources, job lifecycle, chat history — everything with a status | Document content or vectors |
| **Qdrant** | Chunk vectors, chunk text, provenance metadata; hybrid dense + sparse search | Application state or ownership |
| **Redis** | Job queue, caching | Anything durable — it is reconstructible |
| **Object Storage** | Original uploaded files, untouched | Derived artifacts |
| **Neo4j** *(Phase 8)* | Extracted entities, relations, communities — all derived | Anything authoritative; it is rebuildable from the others |

**The load-bearing property of this table:** exactly one container is the source of truth for each kind of data. Qdrant, Redis, and Neo4j can all be wiped and rebuilt from PostgreSQL plus object storage. That is what makes re-chunking with a new strategy, or adding a graph layer, an ordinary operation instead of a migration.

Detail: `architecture.md` §4 (schemas), §7 (deployment).

---

## 6. The Three Decisions That Shape Everything

Most of the structure above follows from three choices. If you understand these, the rest is derivable.

### 6.1 Split the synchronous and asynchronous paths

Ingestion and querying are separate services communicating through a queue and a database, not two code paths in one process.

The query path runs inline on the API request because a user is watching a cursor blink. The ingest path runs in a worker because parsing a 50MB PDF and embedding 800 chunks takes minutes. Without the split, one upload stalls every concurrent chat request.

The second, less obvious payoff is **failure visibility**. With durable job state, a failed ingestion has a status, an error message, a retry count, and a retry button. Without it, the user sees "uploaded" and silently gets nothing back from search.

### 6.2 Keep the retrieval engine free of the web framework

The RAG engine is a library that happens to be called by an API, not a feature of an API. It imports no web framework, touches no database, and reads no files from storage. Callers hand it plain objects and receive plain objects.

This exists to serve driver #2. An eval harness, a CLI script, and a route handler all call the same code the same way, so a retrieval quality number produced offline is a real measurement of production behavior rather than an approximation of it.

### 6.3 Make grounding structural, not a prompt instruction

"Cite your sources" in a system prompt is a request. This system instead makes citation a data structure the model must fill, then independently verifies each filled claim against the chunk it points at before the answer is finalized.

The consequence reaches into every layer: chunks carry provenance metadata through the entire pipeline, chunk IDs are deterministic so they stay valid across re-ingestion, and any future retrieval source must return *chunks* rather than facts — which is precisely why the Phase 8 graph layer returns chunks rather than triples.

Detail: `architecture.md` §11 (decision log, D1–D13).

---

## 7. Deployment Topology

```mermaid
graph LR
    subgraph DEV[Development — one machine]
        DC[Docker Compose<br/>postgres · redis · qdrant<br/>minio · ollama · neo4j P8]
        APIC[api container]
        WC[worker container]
        VITE[Vite dev server]
    end

    subgraph PROD[Production — illustrative]
        LB[Load balancer]
        APIS[API replicas<br/>stateless]
        WKS[Worker replicas<br/>scale on queue depth]
        MAN[(Managed: Postgres · Redis<br/>Qdrant Cloud · S3)]
    end

    DEV -.->|same images,<br/>config differs| PROD
    LB --> APIS
    APIS --> MAN
    WKS --> MAN
```

The development stack is the production stack with different endpoints. MinIO speaks the S3 API, so moving to S3 is a configuration change. The API is stateless and scales horizontally; workers scale independently on queue depth, which is the point of separating them.

Detail: `architecture.md` §7.1, `design.md` §10.

---

## 8. Quality Attribute Targets

| Attribute | Target | How the Architecture Delivers It |
|---|---|---|
| Query latency | First token < 2s, complete < 10s | Retrieval inline; reranking bounded by top-k; SSE streaming so perceived latency is first-token |
| Upload responsiveness | 202 response < 1s | API stores and enqueues only; parsing happens elsewhere |
| Ingestion durability | No accepted upload is lost | Original persisted before processing; job state in PostgreSQL; automatic retry with backoff |
| Answer trustworthiness | ≥ 0.90 citation faithfulness | Verification stage between generation and response |
| Data isolation | No cross-notebook leakage | Per-notebook vector collections; row-level scoping in PostgreSQL |
| Idempotency | Re-upload creates no duplicates | Content hash on ingest; deterministic chunk IDs on index |
| Graceful degradation | Optional components fail quietly | Reranking is skippable; graph retrieval falls back to vector-only |

Detail: `proposal.md` §10, `design.md` §12.

---

## 9. Evolution

The system is built in phases, and the architecture is judged by whether later phases fit without restructuring.

| Phase | Adds | Architectural Impact |
|---|---|---|
| 1–3 | Ingestion, retrieval, grounded generation | Establishes the two-path split and the engine boundary |
| 4 | API + frontend | Consumes the engine; adds no capability to it |
| 5 | Evaluation framework | Validates decision 6.2 — if eval needs a running server, the boundary leaked |
| 6–7 | Audio overview, deployment | Additive |
| **8** | **Knowledge graph (Neo4j)** | **The real test.** A whole new store, a new background job type, and a new retrieval source — added as one optional candidate producer feeding the existing pipeline, defaulting to off, with no change to generation or verification |

Phase 8 is designed so that turning it off returns the system to its Phase 7 behavior exactly, because the graph holds nothing that does not already exist elsewhere.

Detail: `proposal.md` §9 (motivation, kill criterion), `architecture.md` §10 (rollout).

---

## 10. Where to Read Next

| If you want to know… | Read |
|---|---|
| Why this project exists, cost, timeline | `proposal.md` §1–8 |
| Why a knowledge graph, and when | `proposal.md` §9 |
| How the code is layered and what the dependency rule is | `software-architecture.md` §2–3 |
| How to add a document type, reranker, or retrieval mode | `software-architecture.md` §9 |
| Database schemas and the Qdrant/Neo4j models | `architecture.md` §4 |
| API endpoints and payloads | `architecture.md` §6 |
| Configuration and Docker Compose | `architecture.md` §7 |
| Why a specific decision was made | `architecture.md` §11 |
| What happens, in what order, at runtime | `design.md` §5 (sequences), §6 (activities) |
| Use case flows and edge cases | `design.md` §3 |

---

*This document describes structure and intent. When it disagrees with the code, the code is wrong until this document is updated to say otherwise — architecture drift is a defect, not a fact.*
