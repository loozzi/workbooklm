# WorkbookLM — Architecture Detail Document

> **Version:** 1.3
> **Author:** Nguyen Quang Thao
> **Date:** August 2026
> **Parent Document:** WorkbookLM Project Proposal v1.1
> **Status:** Living Document

> **Changelog v1.3** — Added authentication and authorization: Firebase-delegated identity (§2, §5.6), the `users` and `admin_actions` tables plus `notebooks.user_id` and `llm_calls.user_id` (§4.1), auth dependencies and the `/me` + `/admin/*` routes (§6.1–6.3), the `auth_*` settings (§7.2), a rewritten security posture (§8.5), and decisions D16–D20. `src/rag/` is unchanged — the dependency rule absorbed the feature without modification.

> **Changelog v1.2** — Added LLM cost accounting: the `llm_calls` ledger (§4.1), the `LLMClient` / `UsageSink` design and the pricing table (§8.3), the usage endpoint (§6.1–6.2), the `cost_tracking_enabled` setting (§7.2), and decisions D14–D15. Former §8.3–8.4 are renumbered §8.4–8.5. Scope is text-generating calls only; embeddings and reranking are explicitly deferred.

> **Changelog v1.1** — Added the planned Neo4j knowledge-graph layer: graph schema (§4.4), graph components (§5.5), graph API routes and contracts (§6.1–6.2), infrastructure and config additions (§7), graph data flows (§9.3–9.4), the rollout plan (§10), and decisions D9–D13. All graph material is marked **Phase 8 — planned** and describes design intent, not implemented code.

---

## 1. Document Purpose

This document defines the internal architecture of WorkbookLM at the level needed to implement, review, and interview-defend every component. It covers module structure, data models, API contracts, component interactions, infrastructure topology, and cross-cutting concerns. Where the proposal says *what* the system does, this document says *how*.

---

## 2. System Context

WorkbookLM operates as a self-contained application with five external integration points — four of them models or search, plus one identity provider:

```
                  ┌───────────┐   social sign-in   ┌──────────────┐
                  │  End User │◄──────────────────►│   Firebase   │
                  │ (Browser) │   ID token (RS256) │     Auth     │
                  └─────┬─────┘                    └──────┬───────┘
                        │ HTTPS + Bearer <ID token>       │ public keys
                ┌───────▼────────┐                        │ (cached certs)
                │   WorkbookLM   │◄───────────────────────┘
                │   Application  │
                └──┬────┬────┬───┘
                   │    │    │
         ┌─────────┘    │    └─────────┐
         ▼              ▼              ▼
   ┌───────────┐  ┌──────────┐  ┌────────────┐
   │  Ollama   │  │ LLM API  │  │  Cohere /  │
   │  (local)  │  │ (cloud)  │  │ bge-rerank │
   └───────────┘  └──────────┘  └────────────┘
   Embeddings     Generation     Reranking
```

**Identity is delegated; permission is not.** Firebase Authentication runs the social sign-in flow in the browser and issues a short-lived RS256 ID token. WorkbookLM verifies that token locally against Firebase's cached public keys — no network call on the request path — and then consults its own `users` table for the role. Firebase is the authority on *who the caller is*; PostgreSQL is the authority on *what they may do* (§5.6, D17).

The consequence worth noting: the application has **no login endpoint**. No password is stored, no OAuth redirect is implemented, no refresh token is held, no session table exists. Sign-in, refresh and sign-out are entirely client-side SDK operations. The server's only job is to check a signature and read a role.

Adding this touched nothing under `src/rag/`. The engine still receives plain Python objects from a caller that has already decided the caller is allowed to ask.

Firebase is the one external dependency that is **not** substitutable by configuration. That is deliberate and bounded: verification sits behind an `IdentityVerifier` protocol (§5.6), so replacing the provider is one implementation file, and no other module knows the word "Firebase."

**Phase 8 note:** the planned knowledge-graph layer adds Neo4j as an *internal* dependency (self-hosted, alongside PostgreSQL and Qdrant), not a sixth external integration point. It introduces no new external service. See Section 10.

---

## 3. Module Structure

```
workbooklm/
├── docker-compose.yml              # PostgreSQL, Redis, Qdrant, MinIO, Ollama (+ Neo4j in Phase 8)
├── alembic/                        # Database migrations
│   ├── alembic.ini
│   └── versions/
│
├── src/
│   ├── config.py                   # Pydantic Settings — single source of truth
│   │
│   ├── models/                     # SQLAlchemy ORM models (shared across layers)
│   │   ├── __init__.py
│   │   ├── base.py                 # DeclarativeBase, common mixins (TimestampMixin)
│   │   ├── user.py                 # User, UserRole enum ('user' | 'admin')
│   │   ├── admin_action.py         # AdminAction — the cross-user audit trail
│   │   ├── notebook.py             # Notebook (owned: user_id FK)
│   │   ├── source.py               # Source, SourceStatus enum
│   │   ├── ingestion_job.py        # IngestionJob, JobStatus enum
│   │   └── chat.py                 # ChatSession, ChatMessage
│   │
│   ├── services/                   # Thin infra wrappers (no business logic)
│   │   ├── __init__.py
│   │   ├── database.py             # async engine, sessionmaker, get_db dependency
│   │   ├── storage.py              # ObjectStorage protocol + MinIO/S3/FS implementations
│   │   ├── identity.py             # IdentityVerifier protocol + Firebase/dev implementations
│   │   └── queue.py                # ARQ job enqueue helpers
│   │
│   ├── rag/                        # ◆ Core engine — ZERO web-framework imports
│   │   ├── __init__.py
│   │   │
│   │   ├── ingestion/
│   │   │   ├── __init__.py
│   │   │   ├── service.py          # IngestionService: orchestrates load → chunk → embed → upsert
│   │   │   ├── loaders/
│   │   │   │   ├── __init__.py
│   │   │   │   ├── base.py         # LoaderProtocol
│   │   │   │   ├── pdf_loader.py   # PyMuPDF-based, heading + table aware
│   │   │   │   ├── web_loader.py   # Fetch + trafilatura boilerplate strip
│   │   │   │   └── text_loader.py  # Plain text with encoding detection
│   │   │   └── chunkers/
│   │   │       ├── __init__.py
│   │   │       ├── base.py         # ChunkerProtocol
│   │   │       ├── structural.py   # Heading-aware (PDF)
│   │   │       ├── recursive.py    # Recursive character/token splitter
│   │   │       ├── table.py        # Table-as-chunk
│   │   │       └── semantic.py     # Embedding-similarity boundary detection
│   │   │
│   │   ├── retrieval/
│   │   │   ├── __init__.py
│   │   │   ├── pipeline.py         # RetrievalPipeline: rewrite → search → fuse → rerank
│   │   │   ├── query_rewriter.py   # HyDE, multi-query expansion
│   │   │   ├── hybrid_search.py    # Qdrant dense + sparse search, RRF fusion
│   │   │   ├── reranker.py         # RerankerProtocol + Cohere/bge implementations
│   │   │   └── embeddings.py       # EmbeddingService: embed text → vector
│   │   │
│   │   ├── graph/                  # ◇ PHASE 8 — planned, not yet implemented
│   │   │   ├── __init__.py
│   │   │   ├── schema.py           # Node labels, relationship types, Pydantic Entity/Relation models
│   │   │   ├── extractor.py        # GraphExtractor: chunk → entities + relations (LLM structured output)
│   │   │   ├── resolver.py         # EntityResolver: normalize + embed + merge near-duplicate entities
│   │   │   ├── store.py            # GraphStoreProtocol + Neo4jGraphStore (async driver, MERGE upserts)
│   │   │   ├── community.py        # CommunityBuilder: GDS Leiden + LLM community summaries
│   │   │   ├── retriever.py        # GraphRetriever: local / global / hybrid retrieval modes
│   │   │   └── prompts/
│   │   │       ├── extraction.py   # Entity + relationship extraction prompt
│   │   │       └── community.py    # Community summarization prompt
│   │   │
│   │   ├── generation/
│   │   │   ├── __init__.py
│   │   │   ├── service.py          # GenerationService: prompt → LLM → structured output
│   │   │   ├── verifier.py         # CitationVerifier: claim ↔ chunk grounding check
│   │   │   ├── summarizer.py       # Map-reduce / hierarchical notebook summarization
│   │   │   └── prompts/
│   │   │       ├── qa_system.py    # System prompt for grounded Q&A
│   │   │       ├── qa_citation.py  # Citation output format instructions
│   │   │       ├── summary.py      # Summarization prompts (map + reduce)
│   │   │       └── hyde.py         # HyDE hypothetical document prompt
│   │   │
│   │   └── schemas.py              # Pydantic models for rag/ I/O boundaries
│   │                                 (Chunk, RetrievalResult, CitedAnswer, etc.)
│   │
│   ├── workers/
│   │   ├── __init__.py
│   │   ├── ingestion_worker.py     # ARQ worker: pick job → call IngestionService → update DB
│   │   ├── graph_worker.py         # ◇ PHASE 8 — build graph for a completed source
│   │   └── settings.py             # ARQ WorkerSettings (concurrency, retry, timeouts)
│   │
│   └── api/
│       ├── __init__.py
│       ├── app.py                  # FastAPI app factory, lifespan, CORS, middleware
│       ├── auth.py                  # current_user, require_admin, owned_notebook, audit helper
│       ├── dependencies.py         # Dependency injection: get_db, get_rag_services, etc.
│       └── routes/
│           ├── __init__.py
│           ├── admin.py            # /admin/* — users, notebooks, usage, audit log
│           ├── notebooks.py        # CRUD: create, list, get, delete notebook
│           ├── sources.py          # Upload, list, get status, delete, retry source
│           ├── chat.py             # POST /chat (SSE streaming), GET /chat/history
│           ├── summary.py          # POST /summary (SSE streaming)
│           ├── graph.py            # ◇ PHASE 8 — graph status, subgraph query, entity lookup
│           └── health.py           # GET /health (dependency checks), GET /live
│
├── eval/
│   ├── dataset/
│   │   └── qa_pairs.jsonl          # Ground-truth Q&A pairs with source_chunk_ids
│   ├── metrics/
│   │   ├── retrieval.py            # precision@k, recall@k, MRR
│   │   └── faithfulness.py         # Citation faithfulness (LLM-as-judge + NLI)
│   ├── run_eval.py                 # CLI entrypoint: run full eval suite
│   └── compare.py                  # Compare two eval result sets
│
├── scripts/
│   ├── ingest_cli.py               # CLI ingestion (bypasses API, calls rag/ directly)
│   ├── query_cli.py                # CLI query (bypasses API, calls rag/ directly)
│   └── seed_eval.py                # Seed eval dataset from annotated documents
│
├── tests/
│   ├── unit/
│   │   ├── rag/                    # Unit tests for chunkers, loaders, rewriter, verifier
│   │   └── api/                    # Route handler tests with mocked rag/ services
│   ├── integration/
│   │   ├── test_ingestion_e2e.py   # Full ingestion: upload → queue → worker → Qdrant
│   │   └── test_retrieval_e2e.py   # Full retrieval: query → pipeline → cited answer
│   └── conftest.py                 # Fixtures: test DB, test Qdrant, test Redis
│
└── README.md
```

### 3.1 Dependency Rule (Enforced)

```
src/rag/    →  imports: pydantic, langchain, qdrant_client, ollama, standard lib
                        (+ neo4j driver in Phase 8 — a client library, same category as qdrant_client)
              NEVER imports from: src/api/, src/workers/, src/services/, fastapi, sqlalchemy

src/models/ →  imports: sqlalchemy
              shared across api/, workers/, services/ — but NOT imported by rag/

src/api/    →  imports: src/rag/, src/models/, src/services/
              NEVER imported by: src/rag/

src/workers/→  imports: src/rag/, src/models/, src/services/
              NEVER imported by: src/rag/, src/api/

eval/       →  imports: src/rag/ directly (no API, no DB)
scripts/    →  imports: src/rag/ directly (no API, no DB)
```

The `rag/` boundary is strict. It takes plain Python objects (Pydantic models from `rag/schemas.py`) and returns plain Python objects. It never touches the database, never reads from object storage, never enqueues jobs. The caller (API route, worker, CLI script, eval harness) handles all infrastructure before calling into `rag/`.

Identity lands on the application-state side of that line without argument. `services/identity.py` is a thin verifier — it turns a token into a set of claims and knows nothing about roles. The permission decision that follows is business logic and lives in `api/auth.py`, at the entry point, alongside the other things that translate the outside world into engine calls. `rag/` gained no import and no parameter.

Neo4j sits on the same side of that line as Qdrant: it is a *knowledge store* owned by the RAG engine (chunks, entities, relations — all derived from ingested content), not *application state* like notebooks, jobs, or chat history, which stay in PostgreSQL and stay outside `rag/`. This is the rule that decides where any future data lands.

---

## 4. Data Models

### 4.1 PostgreSQL Schema

#### users

Identity mirrored from Firebase, plus the one column Firebase does not own: `role`. See §5.6 for why permission lives here and not in a token claim.

| Column | Type | Constraints | Notes |
|---|---|---|---|
| id | UUID | PK, default uuid4 | Internal identity. Every FK points here, never at the Firebase UID — the provider is replaceable, our primary keys are not |
| firebase_uid | VARCHAR(128) | UNIQUE, NOT NULL | The token's `sub` claim. Stable across provider linking |
| email | VARCHAR(320) | UNIQUE, NOT NULL | From the verified token. Firebase is configured one-account-per-email |
| display_name | VARCHAR(255) | NULLABLE | Provider-supplied; refreshed on each sign-in |
| photo_url | VARCHAR(1000) | NULLABLE | Provider-supplied avatar |
| auth_providers | JSONB | NOT NULL, default `[]` | `["google.com"]`, `["github.com","google.com"]`. Observability only — never read for authorization |
| role | ENUM('user','admin') | NOT NULL, default 'user' | The authority on permission (D17) |
| is_active | BOOLEAN | NOT NULL, default true | Local kill switch, checked on every request. Immediate, unlike Firebase-side disable |
| last_seen_at | TIMESTAMP(tz) | NULLABLE | Throttled write (§5.6) — an SSE chat must not become a write per request |
| created_at | TIMESTAMP(tz) | NOT NULL, default now() | |
| updated_at | TIMESTAMP(tz) | NOT NULL, auto-update | |

**Indexes:** unique on `firebase_uid` (the per-request lookup), unique on `email` (bootstrap and admin search).

No password hash, no salt, no reset token, no session table. That absence is the entire argument for delegating identity (D16).

#### admin_actions

The audit trail that pays for admin's reach (D19). One row per action an admin takes against a resource they do **not** own. Actions on their own notebooks write nothing — a log that records ordinary work stops being read, and a log nobody reads is not a control.

| Column | Type | Constraints | Notes |
|---|---|---|---|
| id | UUID | PK, default uuid4 | |
| admin_user_id | UUID | FK → users.id, NOT NULL, ON DELETE RESTRICT | The trail outlives the convenience of deleting an account |
| action | VARCHAR(64) | NOT NULL | `read_notebook` \| `delete_notebook` \| `read_source` \| `read_chat_session` \| `change_role` \| `deactivate_user` \| `reactivate_user` |
| target_type | VARCHAR(32) | NOT NULL | `user` \| `notebook` \| `source` \| `chat_session` |
| target_id | UUID | NOT NULL | **Deliberately not a foreign key** — the most important row in an audit log is often the one describing something that no longer exists |
| target_owner_id | UUID | FK → users.id, NULLABLE, ON DELETE SET NULL | Whose data was reached |
| detail_json | JSONB | NULLABLE | e.g. `{"from":"user","to":"admin"}` on a role change |
| created_at | TIMESTAMP(tz) | NOT NULL, default now() | |

**Indexes:** `(admin_user_id, created_at DESC)`, `(target_type, target_id, created_at DESC)` — "what did this admin do" and "who touched this notebook".

#### notebooks

| Column | Type | Constraints | Notes |
|---|---|---|---|
| id | UUID | PK, default uuid4 | |
| user_id | UUID | FK → users.id, NOT NULL, ON DELETE CASCADE | **The only ownership column in the system** (D18). Everything else is scoped by `notebook_id` and inherits from here |
| name | VARCHAR(255) | NOT NULL | User-facing notebook title |
| description | TEXT | NULLABLE | Optional description |
| created_at | TIMESTAMP(tz) | NOT NULL, default now() | |
| updated_at | TIMESTAMP(tz) | NOT NULL, auto-update | |

**Index:** `(user_id, updated_at DESC)` — the "my notebooks" query, which is now every notebook list.

#### sources

| Column | Type | Constraints | Notes |
|---|---|---|---|
| id | UUID | PK, default uuid4 | Also used as object storage key |
| notebook_id | UUID | FK → notebooks.id, NOT NULL | CASCADE on notebook delete |
| filename | VARCHAR(500) | NOT NULL | Original filename or URL |
| source_type | ENUM('pdf','web','text') | NOT NULL | Determines loader + chunker selection |
| content_hash | VARCHAR(64) | NOT NULL | SHA-256 of raw content for deduplication |
| file_size_bytes | BIGINT | NOT NULL | Validated ≤ 50MB on upload |
| storage_key | VARCHAR(500) | NOT NULL | Object storage path: `{notebook_id}/{source_id}/{filename}` |
| status | ENUM | NOT NULL, default 'pending' | See SourceStatus below |
| error_message | TEXT | NULLABLE | Populated on failure |
| chunk_count | INTEGER | NULLABLE | Populated on completion |
| metadata_json | JSONB | NULLABLE | Extra source-level metadata (page_count, title, url, fetch_timestamp) |
| created_at | TIMESTAMP(tz) | NOT NULL, default now() | |
| updated_at | TIMESTAMP(tz) | NOT NULL, auto-update | |

**SourceStatus enum:** `pending` → `processing` → `completed` | `failed`

**Unique constraint:** `(notebook_id, content_hash)` — prevents duplicate content within a notebook.

#### ingestion_jobs

| Column | Type | Constraints | Notes |
|---|---|---|---|
| id | UUID | PK, default uuid4 | |
| source_id | UUID | FK → sources.id, NOT NULL | One job per ingestion attempt |
| status | ENUM | NOT NULL, default 'queued' | See JobStatus below |
| retry_count | INTEGER | NOT NULL, default 0 | Incremented on each retry |
| max_retries | INTEGER | NOT NULL, default 3 | |
| error_message | TEXT | NULLABLE | Last error message |
| queued_at | TIMESTAMP(tz) | NOT NULL, default now() | |
| started_at | TIMESTAMP(tz) | NULLABLE | Set when worker picks up job |
| completed_at | TIMESTAMP(tz) | NULLABLE | Set on success or final failure |

**JobStatus enum:** `queued` → `running` → `completed` | `failed` | `dead` (exceeded max_retries)

#### chat_sessions

| Column | Type | Constraints | Notes |
|---|---|---|---|
| id | UUID | PK, default uuid4 | |
| notebook_id | UUID | FK → notebooks.id, NOT NULL | |
| title | VARCHAR(255) | NULLABLE | Auto-generated from first message or user-set |
| created_at | TIMESTAMP(tz) | NOT NULL, default now() | |

#### chat_messages

| Column | Type | Constraints | Notes |
|---|---|---|---|
| id | UUID | PK, default uuid4 | |
| session_id | UUID | FK → chat_sessions.id, NOT NULL | |
| role | ENUM('user','assistant') | NOT NULL | |
| content | TEXT | NOT NULL | Raw message text |
| citations_json | JSONB | NULLABLE | Array of {claim, source_chunk_id, source_id, confidence} |
| retrieved_chunks_json | JSONB | NULLABLE | Snapshot of chunks used for this response |
| model_name | VARCHAR(100) | NULLABLE | Which LLM generated this response |
| created_at | TIMESTAMP(tz) | NOT NULL, default now() | |

#### llm_calls

The cost ledger. One row per attempted call to a text-generating model, written by whichever entry point made the call. Design rationale and the code path that produces these rows are in §8.3.

| Column | Type | Constraints | Notes |
|---|---|---|---|
| id | UUID | PK, default uuid4 | |
| user_id | UUID | FK → users.id, NULLABLE, ON DELETE SET NULL | Who the spend is attributable to. Null for CLI and eval calls. SET NULL for the same reason as `notebook_id` — spend history outlives the account |
| notebook_id | UUID | FK → notebooks.id, NULLABLE, ON DELETE SET NULL | Null for calls made outside a notebook (CLI, eval). Set null rather than cascade — spend history outlives the notebook it was spent on |
| message_id | UUID | FK → chat_messages.id, NULLABLE, ON DELETE SET NULL | Set on the Q&A read path |
| job_id | UUID | FK → ingestion_jobs.id, NULLABLE, ON DELETE SET NULL | Set for calls made inside a worker job |
| operation | VARCHAR(32) | NOT NULL | `query_rewrite` \| `hyde` \| `generate` \| `summarize` \| `deep_search` \| `graph_extract` *(P8)* \| `judge` *(eval)* |
| provider | VARCHAR(32) | NOT NULL | `openai` \| `anthropic` \| `ollama` |
| model | VARCHAR(100) | NOT NULL | Exact model string sent to the provider |
| input_tokens | INTEGER | NOT NULL, default 0 | |
| output_tokens | INTEGER | NOT NULL, default 0 | |
| cached_input_tokens | INTEGER | NOT NULL, default 0 | Prompt-cache hits, billed at a lower rate than fresh input |
| cost_usd | NUMERIC(12,6) | NULLABLE | NULL = model absent from the price table. `0` = local model. Never a float — this is money |
| pricing_version | VARCHAR(16) | NULLABLE | Date stamp of the price table used, so historical rows stay interpretable after a price change |
| latency_ms | INTEGER | NOT NULL | Wall clock around the provider call |
| status | ENUM('ok','error') | NOT NULL | A failed call still consumed input tokens and still gets a row |
| error_type | VARCHAR(64) | NULLABLE | Exception class name, e.g. `RateLimitError` |
| attempt | SMALLINT | NOT NULL, default 1 | One row per attempt; a retried call produces several |
| created_at | TIMESTAMP(tz) | NOT NULL, default now() | |

**Indexes:** `(notebook_id, created_at DESC)`, `(operation, created_at DESC)`, `(model, created_at DESC)`, `(user_id, created_at DESC)` — the four axes every cost question is asked along: which notebook, which step of the pipeline, which model, and now which user. The last one is what `GET /admin/usage` reads.

The worker fills `user_id` by resolving `notebooks.user_id` from the notebook it is already loading. Jobs stay userless and no job payload changed.

No prompt or completion text is stored. This is an accounting ledger, not a transcript; message content already lives in `chat_messages` where it is meant to be read.

### 4.2 Qdrant Collection Schema

One collection per notebook, named `notebook_{notebook_id}` (hyphens replaced with underscores).

**Vector configuration:**

```python
vectors_config={
    "dense": models.VectorParams(
        size=768,                  # Depends on embedding model (e.g., nomic-embed-text)
        distance=models.Distance.COSINE,
    ),
},
sparse_vectors_config={
    "sparse": models.SparseVectorParams(
        modifier=models.Modifier.IDF,  # BM25-style IDF weighting
    ),
},
```

**Point payload schema:**

```json
{
  "source_id": "uuid",
  "source_type": "pdf | web | text",
  "chunk_index": 0,
  "chunk_text": "The actual chunk content...",
  "section_path": "Chapter 3 > 3.2 Architecture > Overview",
  "page_number": 12,
  "url": "https://example.com/article",
  "filename": "architecture_guide.pdf",
  "char_start": 4520,
  "char_end": 5180,
  "token_count": 487
}
```

**Point ID:** Deterministic UUID generated from `source_id + chunk_index` using UUID5 namespace. This ensures idempotent upserts — re-ingesting the same source replaces chunks in place.

### 4.3 Object Storage Layout

```
bucket: workbooklm-uploads
│
├── {notebook_id}/
│   ├── {source_id}/
│   │   └── {original_filename}        # Raw uploaded file, untouched
│   ├── {source_id}/
│   │   └── {original_filename}
│   └── ...
```

Files are stored with the original filename for debuggability. The `source_id` directory prevents name collisions. The bucket structure mirrors the relational hierarchy for easy cleanup on notebook deletion.

### 4.4 Neo4j Graph Schema *(Phase 8 — planned)*

The graph is **derived data**. Every node either mirrors a record that already exists in PostgreSQL/Qdrant (by the same ID) or was extracted from chunk text by an LLM. Dropping the entire database and rebuilding from sources is always a valid recovery path — this is what makes the layer safe to add incrementally.

#### Node labels

| Label | Key Properties | Origin |
|---|---|---|
| `:Notebook` | `id`, `name` | Mirrors `notebooks.id` |
| `:Source` | `id`, `filename`, `source_type`, `url` | Mirrors `sources.id` |
| `:Chunk` | `id`, `chunk_index`, `text`, `section_path`, `page_number`, `source_id` | Mirrors the Qdrant point ID (same UUID5) |
| `:Entity` | `id`, `name`, `normalized_name`, `description`, `aliases[]`, `notebook_id` | LLM-extracted |
| `:Community` | `id`, `level`, `title`, `summary`, `entity_count`, `notebook_id` | Computed by GDS Leiden + LLM summarization |

`:Entity` carries a secondary type label — `:Person`, `:Organization`, `:Concept`, `:Technology`, `:Location`, `:Event` — so type filtering is an index hit rather than a property scan. The type set is fixed and closed: an open-ended taxonomy makes entity resolution and evaluation intractable.

#### Relationship types

| Relationship | Properties | Meaning |
|---|---|---|
| `(:Notebook)-[:HAS_SOURCE]->(:Source)` | — | Ownership; the scoping edge for every query |
| `(:Source)-[:HAS_CHUNK]->(:Chunk)` | — | Provenance |
| `(:Chunk)-[:NEXT]->(:Chunk)` | — | Reading order within a source; enables context-window expansion around a hit |
| `(:Chunk)-[:MENTIONS]->(:Entity)` | `count`, `confidence` | The evidence edge — how the graph gets back to verbatim text |
| `(:Entity)-[:RELATED_TO]->(:Entity)` | `type`, `description`, `confidence`, `evidence_chunk_ids[]` | LLM-extracted semantic relation, always carrying its evidence |
| `(:Entity)-[:IN_COMMUNITY]->(:Community)` | — | Leiden assignment at a given hierarchy level |
| `(:Community)-[:PARENT_OF]->(:Community)` | — | Hierarchy across Leiden levels, for global search at varying granularity |

#### Constraints & indexes

```cypher
CREATE CONSTRAINT chunk_id      IF NOT EXISTS FOR (c:Chunk)     REQUIRE c.id IS UNIQUE;
CREATE CONSTRAINT source_id     IF NOT EXISTS FOR (s:Source)    REQUIRE s.id IS UNIQUE;
CREATE CONSTRAINT notebook_id   IF NOT EXISTS FOR (n:Notebook)  REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT entity_id     IF NOT EXISTS FOR (e:Entity)    REQUIRE e.id IS UNIQUE;
CREATE CONSTRAINT community_id  IF NOT EXISTS FOR (c:Community) REQUIRE c.id IS UNIQUE;

CREATE INDEX entity_notebook_name IF NOT EXISTS
  FOR (e:Entity) ON (e.notebook_id, e.normalized_name);
```

**Entity ID scheme:** `uuid5(NAMESPACE_ENTITY, f"{notebook_id}:{entity_type}:{normalized_name}")`. Deterministic and notebook-scoped, so re-running extraction `MERGE`s onto the same node instead of duplicating it — the same idempotency argument as the Qdrant point IDs (D4).

**Isolation:** every node carries `notebook_id` and every query is scoped by it. This differs from the per-notebook-collection approach used in Qdrant (D7) because Neo4j has no cheap equivalent of dropping a collection per notebook; a single database with an indexed scoping property is the idiomatic model, and notebook deletion becomes `MATCH (n:Notebook {id: $id})-[*]->(x) DETACH DELETE`.

#### PostgreSQL additions for Phase 8

The graph build is tracked in the relational store like any other job:

- `sources.graph_status` — ENUM `not_started | pending | processing | completed | failed`, default `not_started`
- `sources.entity_count` — INTEGER, nullable
- `graph_jobs` table — same shape as `ingestion_jobs` (`id`, `source_id`, `status`, `retry_count`, `error_message`, timestamps)
- `notebooks.graph_enabled` — BOOLEAN, default `false`; the per-notebook opt-in that keeps extraction cost bounded

---

## 5. Component Detail

### 5.1 Ingestion Pipeline (`src/rag/ingestion/`)

#### LoaderProtocol

```python
class LoaderProtocol(Protocol):
    def load(self, file_path: Path, metadata: SourceMetadata) -> LoadedDocument:
        """
        Parse a file into structured content.

        Args:
            file_path: Path to the raw file on disk (downloaded from object storage).
            metadata: Source-level metadata (source_id, source_type, filename, url).

        Returns:
            LoadedDocument containing raw text blocks with structural annotations
            (headings, tables, paragraphs) and source-level metadata.
        """
        ...
```

**Implementations:**

| Loader | Library | Key Behavior |
|---|---|---|
| PdfLoader | PyMuPDF (fitz) | Extracts text block-by-block preserving reading order. Detects headings via font size heuristics. Extracts tables as structured objects. Tracks page numbers per block. Falls back to OCR (Tesseract via pytesseract) for scanned pages with low text density. |
| WebLoader | httpx + trafilatura | Fetches URL content. Trafilatura strips nav, footer, ads, cookie banners. Preserves heading hierarchy from HTML semantics (`<h1>`–`<h6>`). Extracts `<title>`, meta description, canonical URL. |
| TextLoader | chardet + built-in | Detects encoding via chardet. Normalizes line endings. Splits on double newlines as paragraph boundaries. |

#### ChunkerProtocol

```python
class ChunkerProtocol(Protocol):
    def chunk(self, document: LoadedDocument, config: ChunkConfig) -> list[Chunk]:
        """
        Split a loaded document into chunks with metadata.

        Each chunk carries full provenance: source_id, chunk_index,
        section_path, page_number, char_start, char_end.
        """
        ...
```

**Chunker selection logic (in IngestionService):**

```python
def _select_chunker(self, source_type: str, document: LoadedDocument) -> ChunkerProtocol:
    if source_type == "pdf" and document.has_tables:
        return CompositeChunker([StructuralChunker(), TableChunker()])
    elif source_type == "pdf":
        return StructuralChunker()
    elif source_type == "web":
        return RecursiveChunker()  # Content already cleaned by WebLoader
    else:
        return RecursiveChunker()
```

#### ChunkConfig

```python
class ChunkConfig(BaseModel):
    chunk_size: int = 512           # Target size in tokens
    chunk_overlap: int = 64         # Overlap in tokens
    min_chunk_size: int = 50        # Discard chunks below this threshold
    tokenizer: str = "cl100k_base" # tiktoken tokenizer for consistent counting
```

#### IngestionService Orchestration

```python
class IngestionService:
    def __init__(
        self,
        embedding_service: EmbeddingService,
        vector_store: QdrantVectorStore,
    ): ...

    async def ingest(
        self,
        file_path: Path,
        source_metadata: SourceMetadata,
        chunk_config: ChunkConfig | None = None,
    ) -> IngestionResult:
        """
        Full ingestion pipeline: load → chunk → embed → upsert.

        This method is framework-agnostic. It receives a file path and metadata,
        returns an IngestionResult. The caller (worker or CLI) handles DB updates
        and file retrieval from object storage.

        Returns:
            IngestionResult with chunk_count, duration_ms, and any warnings.

        Raises:
            LoaderError: If the file cannot be parsed.
            EmbeddingError: If embedding generation fails.
            VectorStoreError: If Qdrant upsert fails.
        """
        ...
```

### 5.2 Retrieval Pipeline (`src/rag/retrieval/`)

#### RetrievalPipeline (LangGraph)

The retrieval pipeline is implemented as a LangGraph StateGraph with conditional edges. This makes each step independently testable and the flow visible in LangGraph Studio for debugging.

```
                ┌────────────────┐
                │  User Query    │
                │  + notebook_id │
                └───────┬────────┘
                        │
                ┌───────▼────────┐
                │  Query Rewrite │
                │                │
                │  Strategy:     │
                │  ├─ HyDE       │
                │  └─ Multi-query│
                └───────┬────────┘
                        │ rewritten queries[]
                ┌───────▼────────┐
                │  Hybrid Search │
                │                │
                │  For each query:
                │  ├─ Dense search│
                │  ├─ Sparse/BM25│
                │  └─ RRF fusion │
                └───────┬────────┘
                        │ candidate chunks[] (deduplicated)
                ┌───────▼────────┐
                │  Rerank        │
                │                │
                │  Cross-encoder │
                │  score & sort  │
                │  Top-k filter  │
                └───────┬────────┘
                        │ ranked chunks[] (top-k)
                ┌───────▼────────┐
                │  Metadata      │
                │  Filter        │
                │  (optional)    │
                └───────┬────────┘
                        │
                        ▼
                  RetrievalResult
```

**No human gate exists in this pipeline.** Q&A is synchronous and token-streamed (D8), so a node that suspended the run to ask a question would terminate the stream mid-sentence. Retrieval uncertainty surfaces as flagged citations (§5.3) and, once the response completes, as a `low_confidence_answer` observation in the review queue (`hitl.md` §6.4). Gates appear only in the ingestion and graph-build pipelines.

#### Pipeline State

```python
class RetrievalState(TypedDict):
    original_query: str
    notebook_id: str
    rewritten_queries: list[str]
    search_results: list[ScoredChunk]     # After hybrid search + RRF
    reranked_results: list[ScoredChunk]   # After cross-encoder
    final_results: list[ScoredChunk]      # After metadata filter + top-k cut
    metadata_filters: dict | None         # Optional: source_type, source_id, etc.
    config: RetrievalConfig
```

#### RetrievalConfig

```python
class RetrievalConfig(BaseModel):
    rewrite_strategy: Literal["hyde", "multi_query", "none"] = "hyde"
    multi_query_count: int = 3            # Number of queries for multi_query strategy
    dense_top_k: int = 20                 # Candidates from dense search per query
    sparse_top_k: int = 20               # Candidates from sparse search per query
    rrf_k: int = 60                       # RRF constant (standard default)
    rerank_top_k: int = 5                 # Final chunks after reranking
    rerank_model: str = "cohere"          # "cohere" or "bge"
    score_threshold: float = 0.0          # Minimum rerank score to include
```

#### Hybrid Search + RRF Fusion

```python
async def hybrid_search(
    self,
    query: str,
    collection_name: str,
    dense_top_k: int = 20,
    sparse_top_k: int = 20,
) -> list[ScoredChunk]:
    """
    Execute dense and sparse search in parallel, fuse with RRF.

    Dense: embed query via Ollama → cosine similarity search in Qdrant.
    Sparse: Qdrant's built-in sparse vector search (BM25/IDF).

    RRF fusion formula: score(d) = Σ 1 / (k + rank_i(d))
    where k = 60 (standard), rank_i is the rank in search method i.
    """
    ...
```

#### RerankerProtocol

```python
class RerankerProtocol(Protocol):
    async def rerank(
        self,
        query: str,
        chunks: list[ScoredChunk],
        top_k: int = 5,
    ) -> list[ScoredChunk]:
        """
        Re-score chunks using a cross-encoder model.
        Returns chunks sorted by cross-encoder score, truncated to top_k.
        """
        ...
```

| Implementation | Model | Latency | Cost |
|---|---|---|---|
| CohereReranker | rerank-english-v3.0 | ~200-400ms | ~$1/1k searches |
| BGEReranker | BAAI/bge-reranker-v2-m3 | ~100-300ms (local GPU) | $0 |

### 5.3 Generation + Verification (`src/rag/generation/`)

#### GenerationService

```python
class GenerationService:
    def __init__(self, llm: LLMClient, verifier: CitationVerifier): ...

    async def generate_answer(
        self,
        query: str,
        retrieved_chunks: list[ScoredChunk],
        chat_history: list[ChatTurn] | None = None,
        stream: bool = True,
    ) -> AsyncGenerator[AnswerStreamEvent, None] | CitedAnswer:
        """
        Generate a grounded answer with inline citations.

        The LLM is instructed to output structured citations:
        each factual claim maps to one or more source_chunk_ids.

        If stream=True, yields AnswerStreamEvent objects (token, citation, done).
        If stream=False, returns a complete CitedAnswer.

        Post-generation, the CitationVerifier checks each claim.
        """
        ...
```

#### CitedAnswer Schema

```python
class Citation(BaseModel):
    claim: str                     # The specific factual claim
    source_chunk_ids: list[str]    # Chunk IDs supporting this claim
    source_ids: list[str]          # Parent source IDs (for UI source panel linking)
    confidence: float              # Verification confidence (0.0 - 1.0)
    verified: bool                 # Did the verifier confirm support?

class CitedAnswer(BaseModel):
    answer_text: str               # Full answer with citation markers [1], [2], ...
    citations: list[Citation]      # Ordered citation objects
    chunks_used: list[ScoredChunk] # The retrieved chunks (for transparency/debugging)
    model_name: str                # Which LLM generated this
    generation_time_ms: int        # Wall clock time
```

`GenerationService` takes an `LLMClient` rather than a raw `BaseChatModel` because every provider call in the system goes through that wrapper — it is where token usage, latency, and cost are captured (§8.3). The same substitution applies to `QueryRewriter` and `Summarizer`.

#### CitationVerifier

```python
class CitationVerifier:
    """
    Post-generation grounding check.

    For each (claim, cited_chunk) pair, verify the chunk actually
    supports the claim. Uses a lightweight NLI approach:
    embed both claim and chunk, compute cosine similarity.
    If below threshold, flag as unverified.

    Optionally uses LLM-as-judge for higher accuracy (slower, costs more).
    """

    def __init__(
        self,
        embedding_service: EmbeddingService,
        similarity_threshold: float = 0.75,
        use_llm_judge: bool = False,
        llm: BaseChatModel | None = None,
    ): ...

    async def verify(self, answer: CitedAnswer) -> CitedAnswer:
        """
        Returns a new CitedAnswer with verification results populated.
        Unverified claims have verified=False and confidence < threshold.
        """
        ...
```

**Verification strategies (configurable):**

| Strategy | Speed | Accuracy | Cost | When to Use |
|---|---|---|---|---|
| Embedding similarity | Fast (~50ms) | Moderate | $0 | Default for development and real-time responses |
| NLI model (cross-encoder) | Medium (~200ms) | High | $0 (local) | When reranker model is already loaded |
| LLM-as-judge | Slow (~1-2s) | Highest | $$ | Eval pipeline only, not real-time |

### 5.4 Async Worker (`src/workers/`)

```python
# ingestion_worker.py

async def process_ingestion_job(ctx: dict, source_id: str, notebook_id: str) -> None:
    """
    ARQ task function. Called by the worker when a job is dequeued.

    Steps:
    1. Update source status → "processing" in PostgreSQL
    2. Download original file from object storage to temp directory
    3. Call IngestionService.ingest(file_path, metadata)
    4. On success: update source status → "completed", set chunk_count
    5. On failure: update source status → "failed", store error_message
       ARQ handles retry with exponential backoff automatically.
    6. Clean up temp file

    The worker process runs separately from the API process.
    It imports from src/rag/ and src/services/ but never from src/api/.
    """
    ...
```

**ARQ Worker Settings:**

```python
class WorkerSettings:
    functions = [process_ingestion_job]
    redis_settings = RedisSettings(host="localhost", port=6379)

    max_jobs = 3                    # Concurrent ingestion jobs
    job_timeout = 600               # 10 minutes per job (large PDFs)
    retry_jobs = True
    max_tries = 4                   # 1 initial + 3 retries
    retry_delay = 30                # Base delay in seconds (ARQ applies backoff)
    health_check_interval = 30
```

### 5.5 Graph Layer *(`src/rag/graph/` — Phase 8, planned)*

#### GraphExtractor

```python
class GraphExtractor:
    """
    Extract entities and relationships from chunk text via LLM structured output.

    Chunks are batched (default: 5 per call) to amortize prompt overhead —
    extraction is the dominant cost of the graph build, so batch size is the
    main cost/quality dial.

    Every extracted relation carries the chunk IDs it came from. A relation
    the model cannot ground in a specific chunk is dropped, not stored.
    """

    def __init__(self, llm: BaseChatModel, entity_types: list[str], batch_size: int = 5): ...

    async def extract(self, chunks: list[Chunk]) -> ExtractionResult:
        """Returns entities[] and relations[], each tagged with evidence_chunk_ids."""
        ...
```

#### EntityResolver

```python
class EntityResolver:
    """
    Collapse near-duplicate entities ("Qdrant", "Qdrant DB", "qdrant vector store")
    into one canonical node with aliases.

    Three-stage cascade, cheapest first:
      1. Exact match on (notebook_id, entity_type, normalized_name)
      2. Embedding similarity above `merge_threshold` within the same type
      3. Optional LLM adjudication for the ambiguous band near the threshold

    The threshold is tuned on the eval set, not chosen by eye — over-merging
    silently destroys precision and is hard to spot by inspection.
    """

    def __init__(
        self,
        embedding_service: EmbeddingService,
        graph_store: GraphStoreProtocol,
        merge_threshold: float = 0.92,
        use_llm_adjudication: bool = False,
    ): ...

    async def resolve(self, entities: list[Entity], notebook_id: str) -> list[ResolvedEntity]: ...
```

Similarity landing in the ambiguous band (0.85–0.92) is the system's primary **human gate**. The resolver does not wait for anyone: it applies the conservative default (do not merge), emits an `entity_merge` review task carrying the candidate pair, and lets the build run finish. If a curator later judges the two to be the same entity, that decision starts a *new*, narrowly scoped graph run rather than resuming this one. The mechanism is specified in `hitl.md` §6 and the node contract in §8.6 below.

#### GraphStoreProtocol

```python
class GraphStoreProtocol(Protocol):
    async def upsert_chunks(self, notebook_id: str, source_id: str, chunks: list[Chunk]) -> None: ...
    async def upsert_entities(self, notebook_id: str, entities: list[ResolvedEntity]) -> None: ...
    async def upsert_relations(self, notebook_id: str, relations: list[Relation]) -> None: ...
    async def neighborhood(
        self, notebook_id: str, entity_ids: list[str], hops: int = 2, limit: int = 50,
    ) -> Subgraph: ...
    async def communities(self, notebook_id: str, level: int = 1) -> list[Community]: ...
    async def delete_source(self, notebook_id: str, source_id: str) -> None: ...
```

All writes are `MERGE`-based and therefore idempotent, matching the vector store's upsert semantics:

```cypher
UNWIND $entities AS e
MERGE (n:Entity {id: e.id})
  ON CREATE SET n.name = e.name, n.normalized_name = e.normalized_name,
                n.notebook_id = $notebook_id, n.created_at = datetime()
  ON MATCH  SET n.aliases = apoc.coll.toSet(coalesce(n.aliases, []) + e.aliases),
                n.description = coalesce(e.description, n.description)
WITH n, e
CALL apoc.create.addLabels(n, [e.entity_type]) YIELD node
RETURN count(node)
```

#### GraphRetriever

```python
class GraphRetriever:
    """
    Graph-side candidate generation. Returns ScoredChunk objects — the same
    type the vector path produces — so results merge into the existing
    RRF + rerank + verify pipeline without special-casing downstream.

    Modes:
      local  — resolve query entities → k-hop neighborhood → evidence chunks
      global — map over community summaries at `community_level`, then reduce
      hybrid — vector top-k first, expand from entities mentioned in those chunks
    """

    async def retrieve(
        self, query: str, notebook_id: str, config: GraphRetrievalConfig,
    ) -> list[ScoredChunk]: ...
```

```python
class GraphRetrievalConfig(BaseModel):
    mode: Literal["local", "global", "hybrid"] = "hybrid"
    hops: int = 2                     # Traversal depth for local/hybrid
    max_entities: int = 10            # Anchor entities per query
    max_chunks: int = 20              # Evidence chunks pulled from the subgraph
    community_level: int = 1          # Leiden hierarchy level for global mode
    graph_weight: float = 0.5         # Weight of graph candidates in RRF fusion
```

`RetrievalConfig` (§5.2) gains one field — `retrieval_mode: Literal["vector", "graph", "hybrid"] = "vector"` — plus an optional nested `GraphRetrievalConfig`. Default stays `vector`, so Phase 8 changes no existing behavior until it is explicitly turned on.

**Degradation:** if Neo4j is unreachable or the notebook has `graph_enabled = false`, `GraphRetriever` returns an empty candidate list and logs a warning. Retrieval continues on vector results alone. The graph is never on the critical path for producing an answer.

#### Graph Worker

```python
# graph_worker.py

async def process_graph_job(ctx: dict, source_id: str, notebook_id: str) -> None:
    """
    ARQ task, enqueued after a source reaches status "completed".

    1. Update source.graph_status → "processing"
    2. Scroll all chunks for this source from Qdrant
    3. GraphExtractor.extract(chunks)            ← dominant cost
    4. EntityResolver.resolve(entities)
    5. GraphStore.upsert_chunks / upsert_entities / upsert_relations
    6. If this is the notebook's last pending graph job:
         CommunityBuilder.rebuild(notebook_id)   ← GDS Leiden + LLM summaries
    7. Update source.graph_status → "completed", set entity_count

    Runs on the same worker process but a separate queue with lower
    concurrency — extraction is LLM-bound and must not starve ingestion,
    which is what the user is actually waiting on.
    """
    ...
```

---

### 5.6 Identity & Authorization (`src/services/identity.py`, `src/api/auth.py`)

Two files, split along the dependency rule: one turns a token into claims, the other turns claims into a decision.

**`IdentityVerifier` protocol** — the same structural-protocol pattern as `ObjectStorageProtocol` and `RerankerProtocol`.

```python
class VerifiedIdentity(BaseModel):
    provider_uid: str          # Firebase `sub`
    email: str
    display_name: str | None
    photo_url: str | None
    providers: list[str]       # ["google.com"], ["github.com", "google.com"]

class IdentityVerifier(Protocol):
    async def verify(self, token: str) -> VerifiedIdentity: ...
```

| Implementation | Selected by | Behavior |
|---|---|---|
| `FirebaseIdentityVerifier` | `auth_provider="firebase"` | Validates the RS256 signature against Firebase's public certificates, then `iss == https://securetoken.google.com/{project_id}`, `aud == {project_id}`, `exp`, `iat`, and a non-empty `sub` |
| `DevIdentityVerifier` | `auth_provider="dev"` | Accepts `dev:<email>` and synthesizes an identity. Refuses to construct when the environment is production |

The dev implementation is not a convenience — it is what keeps the test suite and the CLI scripts free of a network dependency. Unit tests, integration tests and offline development need no Firebase project.

**Verification makes no network call.** Firebase's public certificates are cached in-process and refreshed per their `Cache-Control` max-age. `check_revoked` is deliberately left off: it costs an Identity Toolkit round trip per request to buy a revocation guarantee that `users.is_active` already provides locally, immediately, and for free.

#### Just-in-time provisioning

There is no registration endpoint. The first valid token bearing an unknown `firebase_uid` inserts a `users` row inside the request:

```python
role = UserRole.ADMIN if identity.email in settings.bootstrap_admin_emails else UserRole.USER
```

That is how the first administrator exists without a seed script or a manual `UPDATE`. The insert is `ON CONFLICT (firebase_uid) DO UPDATE`, so two concurrent first requests produce one user rather than an integrity error.

#### The three dependencies

The entire enforcement surface is three FastAPI dependencies. No route handler writes an ownership check by hand.

| Dependency | Does | Raises |
|---|---|---|
| `current_user` | Verify token → load or provision the user → reject if inactive → cache on `request.state.user` | 401 missing / invalid / expired, 403 disabled |
| `require_admin` | `current_user` + role check | 403 |
| `owned_notebook(id)` | `current_user` + load notebook + owner check. Admin bypasses the check and writes an `admin_actions` row | 404 |

`last_seen_at` is written at most once per `auth_last_seen_throttle_seconds` per user, so a long chat does not turn every SSE request into a database write.

#### Error contract

| Condition | Status | `error.code` | What the client should do |
|---|---|---|---|
| No or malformed `Authorization` header | 401 | `AUTH_MISSING_TOKEN` | Redirect to sign-in |
| Bad signature, wrong `aud`, wrong `iss` | 401 | `AUTH_INVALID_TOKEN` | Sign out |
| `exp` in the past | 401 | `AUTH_TOKEN_EXPIRED` | Refresh via the SDK and **retry once** |
| `is_active = false` | 403 | `AUTH_ACCOUNT_DISABLED` | Terminal message; do not retry |
| Non-admin on `/admin/*` | 403 | `AUTH_FORBIDDEN` | |
| Notebook not owned, caller not admin | 404 | `NOTEBOOK_NOT_FOUND` | Indistinguishable from a nonexistent ID |

Expiry is a separate code from invalidity on purpose. They are both 401, but one means *refresh and continue* and the other means *you are signed out*; collapsing them produces an application that logs users out every hour.

#### Why one ownership check is enough

`notebooks.user_id` is the only ownership column in the schema, and that is sufficient because every other store is already keyed by `notebook_id`:

| Store | Scoping that already existed | Established by |
|---|---|---|
| PostgreSQL | `sources`, `ingestion_jobs`, `chat_sessions`, `llm_calls` all carry `notebook_id` | §4.1 |
| Qdrant | One collection per notebook, `notebook_{id}` | D7 |
| Object storage | Key prefix `{notebook_id}/{source_id}/…` | §4.3 |
| Neo4j *(Phase 8)* | Every node carries `notebook_id`; every query is scoped by it | D13 |

Proving that the caller owns a notebook therefore secures the entire subtree beneath it. This is worth naming because it was not planned: per-notebook isolation was chosen for deletion simplicity and blast-radius control, and it turned out to be exactly the shape multi-tenancy needed. A design that had used one shared Qdrant collection with payload filters would be adding a user filter to every search call right now.

---

## 6. API Design

### 6.1 Route Summary

All routes are prefixed with `/api/v1`. Every route requires `Authorization: Bearer <firebase_id_token>` except `/health` and `/live` — a liveness probe that needs a token is not a liveness probe.

**There is no `/auth/login`, `/auth/callback`, `/auth/refresh` or `/auth/logout`.** Sign-in, token refresh and sign-out are client-side Firebase SDK operations. Their absence from this table is the fastest way to explain the design.

| Method | Path | Role | Description | Response |
|---|---|---|---|---|
| GET | `/me` | any | Current profile, role, notebook count | 200 + CurrentUser |
| POST | `/notebooks` | any | Create a notebook (owned by the caller) | 201 + Notebook |
| GET | `/notebooks` | any | List **the caller's** notebooks | 200 + Notebook[] |
| GET | `/notebooks/{id}` | owner | Get notebook detail (with source summary) | 200 + NotebookDetail |
| DELETE | `/notebooks/{id}` | owner | Delete notebook + all sources + Qdrant collection | 204 |
| POST | `/notebooks/{id}/sources` | owner | Upload a document or submit a URL | 202 + Source (status: pending) |
| GET | `/notebooks/{id}/sources` | owner | List sources with status | 200 + Source[] |
| GET | `/sources/{id}` | owner | Get source detail + status | 200 + SourceDetail |
| DELETE | `/sources/{id}` | owner | Delete source + chunks from Qdrant | 204 |
| POST | `/sources/{id}/retry` | owner | Retry a failed ingestion | 202 + Source (status: pending) |
| POST | `/notebooks/{id}/chat` | owner | Send a question (SSE stream) | 200 + SSE stream |
| GET | `/notebooks/{id}/chat/sessions` | owner | List chat sessions | 200 + ChatSession[] |
| GET | `/chat/sessions/{id}/messages` | owner | Get messages in a session | 200 + ChatMessage[] |
| POST | `/notebooks/{id}/summary` | owner | Generate notebook summary (SSE stream) | 200 + SSE stream |
| POST | `/notebooks/{id}/deep-search` | owner | Search the web for sources | 200 + SearchResult[] |
| POST | `/notebooks/{id}/deep-search/ingest` | owner | Ingest selected search results | 202 + Source[] |
| GET | `/notebooks/{id}/usage` | owner | LLM token and cost totals for the notebook | 200 + UsageReport |
| GET | `/admin/users` | admin | List users with notebook and spend totals | 200 + AdminUser[] |
| PATCH | `/admin/users/{id}` | admin | Set `role` and/or `is_active` | 200 + AdminUser |
| GET | `/admin/notebooks` | admin | All notebooks, with owner | 200 + AdminNotebook[] |
| GET | `/admin/usage` | admin | System-wide cost, grouped by user, model, or operation | 200 + AdminUsageReport |
| GET | `/admin/audit` | admin | The `admin_actions` log, filterable by admin and target | 200 + AdminAction[] |
| GET | `/health` | **none** | Per-dependency health (Postgres, Qdrant, object storage) | 200 all up, 503 any down |
| GET | `/live` | **none** | Liveness check — touches no dependency | 200 |
| POST | `/notebooks/{id}/graph/build` *(Phase 8)* | owner | Enable graph + enqueue build for all completed sources | 202 + GraphBuildStatus |
| GET | `/notebooks/{id}/graph/status` *(Phase 8)* | owner | Per-source graph build progress | 200 + GraphBuildStatus |
| GET | `/notebooks/{id}/graph` *(Phase 8)* | owner | Fetch subgraph for visualization (optionally filtered by entity or type) | 200 + Subgraph |
| GET | `/notebooks/{id}/graph/entities/{entity_id}` *(Phase 8)* | owner | Entity detail: neighbors + all evidence chunks | 200 + EntityDetail |
| DELETE | `/notebooks/{id}/graph` *(Phase 8)* | owner | Drop the notebook's graph (vector search unaffected) | 204 |

**`owner` means owner-or-admin.** An admin reaching a notebook they do not own is served the real resource and writes an `admin_actions` row (§5.6, D19). A non-admin gets `404`, not `403` — a `403` would confirm the notebook exists (D20).

### 6.2 Key Request/Response Contracts

#### POST /notebooks/{id}/sources (File Upload)

```
Content-Type: multipart/form-data

file: <binary>
source_type: "pdf" | "text"    (auto-detected if omitted)
```

**Response (202):**

```json
{
  "id": "uuid",
  "notebook_id": "uuid",
  "filename": "architecture_guide.pdf",
  "source_type": "pdf",
  "status": "pending",
  "file_size_bytes": 2483200,
  "created_at": "2026-08-13T10:30:00Z"
}
```

#### POST /notebooks/{id}/sources (URL Submission)

```json
{
  "url": "https://example.com/article",
  "source_type": "web"
}
```

#### POST /notebooks/{id}/chat

```json
{
  "message": "What are the key architectural decisions?",
  "session_id": "uuid | null",
  "retrieval_config": {
    "rewrite_strategy": "hyde",
    "rerank_top_k": 5
  }
}
```

**Response (SSE stream):**

```
event: token
data: {"text": "The"}

event: token
data: {"text": " key"}

event: token
data: {"text": " architectural"}

...

event: citation
data: {"index": 1, "claim": "The system uses event-driven architecture", "source_chunk_ids": ["chunk_uuid"], "source_id": "source_uuid", "confidence": 0.92, "verified": true}

event: done
data: {"session_id": "uuid", "message_id": "uuid", "generation_time_ms": 3200, "model_name": "gpt-4o-mini", "chunks_used_count": 5}
```

#### POST /notebooks/{id}/deep-search

```json
{
  "query": "transformer architecture attention mechanism research papers",
  "max_results": 10
}
```

**Response (200):**

```json
{
  "results": [
    {
      "title": "Attention Is All You Need",
      "url": "https://arxiv.org/abs/1706.03762",
      "snippet": "We propose a new simple network architecture...",
      "domain": "arxiv.org",
      "relevance_score": 0.95
    }
  ]
}
```

#### POST /notebooks/{id}/deep-search/ingest

```json
{
  "urls": [
    "https://arxiv.org/abs/1706.03762",
    "https://example.com/transformer-guide"
  ]
}
```

**Response (202):**

```json
{
  "sources": [
    {"id": "uuid", "url": "https://arxiv.org/abs/1706.03762", "status": "pending"},
    {"id": "uuid", "url": "https://example.com/transformer-guide", "status": "pending"}
  ]
}
```

#### GET /notebooks/{id}/usage

Aggregates the `llm_calls` ledger (§4.1) for one notebook. Query params: `since` and `until` (ISO 8601; default is notebook creation → now).

**Response (200):**

```json
{
  "notebook_id": "uuid",
  "window": {"since": "2026-08-01T00:00:00Z", "until": "2026-08-17T00:00:00Z"},
  "total_calls": 128,
  "total_cost_usd": "0.412300",
  "unpriced_calls": 0,
  "by_operation": [
    {"operation": "generate",      "calls": 62, "input_tokens": 388400, "output_tokens": 41200, "cost_usd": "0.331900"},
    {"operation": "query_rewrite", "calls": 62, "input_tokens":  12400, "output_tokens":  3100, "cost_usd": "0.004700"},
    {"operation": "summarize",     "calls":  4, "input_tokens":  91000, "output_tokens":  6200, "cost_usd": "0.075700"}
  ]
}
```

`cost_usd` is serialized as a string, not a number — JSON floats cannot represent decimal currency exactly, and the column is `NUMERIC` for the same reason. `unpriced_calls` counts rows whose model was missing from the price table; when it is non-zero, `total_cost_usd` is a lower bound and the response is honest about that rather than quietly under-reporting.

#### GET /me

The only identity endpoint. It does not sign anyone in — by the time the handler runs, the caller is already authenticated. It exists so the frontend can render the right chrome without decoding the token itself.

**Response (200):**

```json
{
  "id": "uuid",
  "email": "thao@example.com",
  "display_name": "Nguyen Quang Thao",
  "photo_url": "https://lh3.googleusercontent.com/...",
  "role": "admin",
  "auth_providers": ["google.com", "github.com"],
  "notebook_count": 7,
  "created_at": "2026-08-18T09:14:02Z"
}
```

`role` is read from `users`, not from the token (D17). A demotion is visible on the caller's next request, without waiting for the token to expire.

#### PATCH /admin/users/{id}

The only route that changes a permission. Both fields are optional; sending neither is a `422`.

**Request:**

```json
{"role": "admin", "is_active": true}
```

**Response (200):** the updated `AdminUser`.

Two rules the handler enforces, both about the same failure mode — an administrator locking the system out of itself:

| Rule | Status on violation |
|---|---|
| An admin cannot change their own `role` or `is_active` | 409 `ADMIN_SELF_MODIFICATION` |
| The last active admin cannot be demoted or deactivated | 409 `ADMIN_LAST_ACTIVE` |

The change writes an `admin_actions` row with `action: "change_role"` and `detail_json: {"from": "user", "to": "admin"}` before returning. Setting `is_active: false` takes effect on the target's very next request — this is the revocation path that does not wait on token expiry (§5.6).

#### GET /admin/usage

The same aggregation as `GET /notebooks/{id}/usage`, unscoped and with a `group_by` of `user`, `model`, or `operation`. Same serialization rules: `cost_usd` as a string, `unpriced_calls` reported rather than hidden.

**Response (200), `group_by=user`:**

```json
{
  "window": {"since": "2026-08-01T00:00:00Z", "until": "2026-09-01T00:00:00Z"},
  "group_by": "user",
  "total_calls": 4182,
  "total_cost_usd": "14.882100",
  "unpriced_calls": 12,
  "groups": [
    {"key": "uuid", "email": "thao@example.com", "calls": 3011, "cost_usd": "11.204400"},
    {"key": null,   "email": null,               "calls":  388, "cost_usd": "1.093200"}
  ]
}
```

The `null` group is real and is not a bug: `llm_calls.user_id` is `ON DELETE SET NULL`, so spend by deleted accounts survives them, and eval and CLI calls never had a user. Folding that into another row would misreport what each remaining user cost.

#### GET /admin/audit

Reads `admin_actions` (§4.1). Query params: `admin_user_id`, `target_type`, `target_id`, `since`, `until`, `limit` (default 50, max 500). Ordered newest first.

**Response (200):**

```json
{
  "total": 3,
  "actions": [
    {
      "id": "uuid",
      "admin": {"id": "uuid", "email": "thao@example.com"},
      "action": "read_chat_session",
      "target_type": "chat_session",
      "target_id": "uuid",
      "target_owner": {"id": "uuid", "email": "user@example.com"},
      "detail": null,
      "created_at": "2026-08-18T11:02:41Z"
    }
  ]
}
```

`target_owner` is `null` when that account has since been deleted, and the row remains. This endpoint is read-only by design: there is no route that deletes an audit row, and `admin_user_id` is `ON DELETE RESTRICT`, so the trail cannot be erased through the API or by deleting the account that made it.

#### GET /notebooks/{id}/graph *(Phase 8)*

Returns a visualization-ready subgraph. Node and edge shapes are deliberately flat so the frontend can hand them straight to a force-directed renderer.

```json
{
  "nodes": [
    {"id": "ent_uuid", "label": "Qdrant", "type": "Technology", "mention_count": 14, "community_id": "com_uuid"},
    {"id": "ent_uuid2", "label": "HNSW", "type": "Concept", "mention_count": 6, "community_id": "com_uuid"}
  ],
  "edges": [
    {
      "source": "ent_uuid",
      "target": "ent_uuid2",
      "type": "USES_INDEX",
      "description": "Qdrant uses HNSW for approximate nearest neighbor search",
      "confidence": 0.91,
      "evidence_chunk_ids": ["chunk_uuid_1", "chunk_uuid_2"]
    }
  ],
  "communities": [
    {"id": "com_uuid", "level": 1, "title": "Vector Search Infrastructure", "entity_count": 12}
  ],
  "truncated": false
}
```

`evidence_chunk_ids` is present on every edge, which is what lets the UI make a graph edge clickable back to the exact passage it was extracted from — the graph inherits the same citation guarantee as the chat answers.

#### POST /notebooks/{id}/chat with graph mode *(Phase 8)*

Graph retrieval is expressed entirely through the existing chat contract — no new endpoint:

```json
{
  "message": "How does the reranker relate to the vector store in these papers?",
  "session_id": null,
  "retrieval_config": {
    "retrieval_mode": "hybrid",
    "rewrite_strategy": "hyde",
    "rerank_top_k": 5,
    "graph": { "mode": "hybrid", "hops": 2, "graph_weight": 0.5 }
  }
}
```

The SSE stream gains one optional event so the UI can show which graph path produced an answer:

```
event: graph_context
data: {"anchor_entities": ["Qdrant", "bge-reranker"], "hops_traversed": 2, "subgraph_chunk_ids": ["chunk_uuid_1", "chunk_uuid_7"]}
```

### 6.3 Route Handler Pattern

Every route handler follows the same thin pattern — no business logic in the handler itself:

```python
@router.post("/{notebook_id}/chat")
async def chat(
    request: ChatRequest,
    notebook: Notebook = Depends(owned_notebook),      # authn + authz + existence
    user: User = Depends(current_user),
    db: AsyncSession = Depends(get_db),
    retrieval_pipeline: RetrievalPipeline = Depends(get_retrieval_pipeline),
    generation_service: GenerationService = Depends(get_generation_service),
) -> EventSourceResponse:
    # 1. Nothing to validate — owned_notebook already verified the token,
    #    loaded the notebook, checked ownership, and audited any admin bypass.
    #    It raised 401 / 403 / 404 before this line ran.

    # 2. Load chat history if session_id provided
    history = await load_chat_history(db, request.session_id) if request.session_id else []

    # 3. Call rag/ retrieval pipeline
    retrieval_result = await retrieval_pipeline.retrieve(
        query=request.message,
        collection_name=f"notebook_{notebook_id}",
        config=request.retrieval_config or RetrievalConfig(),
    )

    # 4. Call rag/ generation service (streaming)
    async def event_generator():
        async for event in generation_service.generate_answer(
            query=request.message,
            retrieved_chunks=retrieval_result.chunks,
            chat_history=history,
            stream=True,
        ):
            yield event.to_sse()

        # 5. Persist chat message and the cost ledger row after generation
        await save_chat_message(db, ...)
        await record_llm_calls(db, user_id=user.id, notebook_id=notebook.id, ...)

    return EventSourceResponse(event_generator())
```

**What changed when auth landed:** the `get_or_404` line became a dependency, and `user.id` became available for the ledger. Nothing else. That is the whole point of putting the check in `owned_notebook` rather than in each handler — an authorization rule expressed once cannot be forgotten in the twentieth route, and the handler stays a description of what the endpoint *does* rather than who is allowed to call it.

The rule that keeps it that way: **a route handler never reads `user.role` and never compares a `user_id`.** If a handler needs a permission decision the three dependencies cannot express, the dependency is what should grow.

---

## 7. Infrastructure & Deployment

### 7.1 Docker Compose (Development)

```yaml
services:
  postgres:
    image: postgres:16-alpine
    environment:
      POSTGRES_DB: workbooklm
      POSTGRES_USER: workbooklm
      POSTGRES_PASSWORD: localdev
    ports: ["5432:5432"]
    volumes: ["pgdata:/var/lib/postgresql/data"]

  redis:
    image: redis:7-alpine
    ports: ["6379:6379"]

  qdrant:
    image: qdrant/qdrant:v1.12.0
    ports: ["6333:6333", "6334:6334"]
    volumes: ["qdrant_data:/qdrant/storage"]

  minio:
    image: minio/minio:latest
    command: server /data --console-address ":9001"
    environment:
      MINIO_ROOT_USER: minioadmin
      MINIO_ROOT_PASSWORD: minioadmin
    ports: ["9000:9000", "9001:9001"]
    volumes: ["minio_data:/data"]

  # ── Phase 8 (planned) ──────────────────────────────────────
  neo4j:
    image: neo4j:5-community
    environment:
      NEO4J_AUTH: neo4j/localdev
      NEO4J_PLUGINS: '["apoc","graph-data-science"]'
      NEO4J_dbms_memory_heap_max__size: 2G
    ports: ["7474:7474", "7687:7687"]   # Browser UI, Bolt
    volumes: ["neo4j_data:/data"]
  # ───────────────────────────────────────────────────────────

  ollama:
    image: ollama/ollama:latest
    ports: ["11434:11434"]
    volumes: ["ollama_data:/root/.ollama"]
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: 1
              capabilities: [gpu]

  api:
    build: .
    command: uvicorn src.api.app:create_app --host 0.0.0.0 --port 8000 --factory
    ports: ["8000:8000"]
    env_file: .env
    depends_on: [postgres, redis, qdrant, minio, ollama]

  worker:
    build: .
    command: arq src.workers.settings.WorkerSettings
    env_file: .env
    depends_on: [postgres, redis, qdrant, minio, ollama]

volumes:
  pgdata:
  qdrant_data:
  minio_data:
  ollama_data:
  neo4j_data:      # Phase 8
```

Note that `api` and `worker` gain `neo4j` in `depends_on` when Phase 8 lands, but neither becomes hard-dependent on it at runtime — `/ready` reports Neo4j separately and a graph outage degrades to vector-only retrieval rather than failing the service.

### 7.2 Configuration (`src/config.py`)

```python
class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="WLM_")

    # Auth (§5.6)
    auth_enabled: bool = True
    auth_provider: Literal["firebase", "dev"] = "firebase"
    firebase_project_id: str | None = None
    firebase_credentials_path: str | None = None   # service account JSON
    bootstrap_admin_emails: list[str] = []         # JIT-provisioned with role='admin'
    auth_last_seen_throttle_seconds: int = 300     # Cap last_seen_at writes per user
    admin_audit_enabled: bool = True               # Local dev only reason to turn off

    # Database
    database_url: str = "postgresql+asyncpg://workbooklm:localdev@localhost:5432/workbooklm"

    # Redis
    redis_url: str = "redis://localhost:6379"

    # Qdrant
    qdrant_host: str = "localhost"
    qdrant_port: int = 6333

    # Object Storage
    storage_backend: Literal["minio", "s3", "filesystem"] = "minio"
    storage_endpoint: str = "localhost:9000"
    storage_access_key: str = "minioadmin"
    storage_secret_key: str = "minioadmin"
    storage_bucket: str = "workbooklm-uploads"

    # Ollama
    ollama_base_url: str = "http://localhost:11434"
    embedding_model: str = "nomic-embed-text"

    # LLM
    llm_provider: Literal["openai", "anthropic", "ollama"] = "openai"
    llm_model: str = "gpt-4o-mini"
    llm_api_key: str | None = None

    # Cost accounting (§8.3) — prices themselves live in code, not here
    cost_tracking_enabled: bool = True        # Off = skip DB persistence; the log line still happens

    # Reranker
    reranker_provider: Literal["cohere", "bge"] = "cohere"
    cohere_api_key: str | None = None

    # Ingestion
    max_file_size_mb: int = 50
    max_sources_per_notebook: int = 20
    default_chunk_size: int = 512
    default_chunk_overlap: int = 64

    # Worker
    worker_max_retries: int = 3
    worker_job_timeout: int = 600

    # ── Graph / Neo4j (Phase 8 — planned) ──
    graph_enabled: bool = False               # Global kill switch; off until Phase 8 ships
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = "localdev"
    neo4j_database: str = "neo4j"

    graph_extraction_llm: str = "ollama"      # "ollama" (cheap default) or the cloud llm_provider
    graph_extraction_batch_size: int = 5      # Chunks per extraction LLM call
    graph_entity_types: list[str] = [
        "Person", "Organization", "Concept", "Technology", "Location", "Event",
    ]
    graph_entity_merge_threshold: float = 0.92
    graph_default_hops: int = 2
    graph_community_levels: int = 2           # Leiden hierarchy depth
    graph_job_timeout: int = 1800             # 30 min — extraction is slower than ingestion
```

All configuration flows through this single `Settings` class. No magic strings scattered across modules. Environment variables use the `WLM_` prefix to avoid collisions.

Two auth settings are refused at startup rather than trusted:

- `auth_enabled = False` runs every request as a synthetic local user. It exists so `docker compose up` yields a working system with no Firebase project, and the app **fails to start** if it is set while the environment is production.
- `auth_provider = "dev"` is refused the same way, for the same reason. A verifier that accepts `dev:someone@example.com` as proof of identity is a development tool, and the only safe place to enforce that is the process that reads the config.

---

## 8. Cross-Cutting Concerns

### 8.1 Error Handling Strategy

Errors are categorized into three tiers:

| Tier | Example | Handling |
|---|---|---|
| **User error** (4xx) | File too large, invalid notebook_id, unsupported format | Return structured error response with actionable message |
| **Transient infra** (retryable) | Ollama timeout, Qdrant connection reset, LLM rate limit | Retry with exponential backoff (worker: automatic via ARQ; API: manual retry) |
| **Fatal** (5xx) | Corrupted PDF, unrecoverable parse error | Log full traceback, mark source as "failed" with error_message, surface to user |

**rag/ layer exceptions** (never raise HTTP exceptions):

```python
class RAGError(Exception): ...
class LoaderError(RAGError): ...         # File parsing failures
class ChunkerError(RAGError): ...        # Chunking failures
class EmbeddingError(RAGError): ...      # Embedding generation failures
class VectorStoreError(RAGError): ...    # Qdrant operation failures
class GenerationError(RAGError): ...     # LLM generation failures
class VerificationError(RAGError): ...   # Citation verification failures

# Phase 8
class GraphError(RAGError): ...          # Base for graph layer failures
class ExtractionError(GraphError): ...   # Entity/relation extraction failures
class GraphStoreError(GraphError): ...   # Neo4j connection or Cypher failures
```

`GraphError` is treated differently from its siblings on the **read** path: `GraphStoreError` during retrieval is caught inside the pipeline, logged, and swallowed — the query proceeds on vector candidates alone. On the **write** path (graph worker) it behaves like any other job failure: retry with backoff, then mark `sources.graph_status = failed` while leaving `sources.status = completed` untouched, since search still works.

The API layer catches `RAGError` subtypes and maps them to appropriate HTTP responses. The worker layer catches them and updates PostgreSQL job/source records.

### 8.2 Logging & Observability

| Concern | Tool | Notes |
|---|---|---|
| Structured logging | `structlog` | JSON output in production, pretty-print in dev. Every log line includes `notebook_id`, `source_id`, `job_id` where applicable. |
| Ingestion metrics | Custom timing decorators | Log `load_ms`, `chunk_ms`, `embed_ms`, `upsert_ms` per source for bottleneck identification. |
| Retrieval metrics | Custom timing decorators | Log `rewrite_ms`, `search_ms`, `rerank_ms`, `generate_ms` per query. |
| LLM cost | `LLMClient` wrapper + `llm_calls` table | One `llm.call` log line and one ledger row per provider call: operation, model, token counts, `cost_usd`, `latency_ms`. See §8.3. |
| Health checks | `/live` + `/health` | Liveness (the process answers) vs. dependency health (Postgres, Qdrant, object storage each reported by name; 503 if any is down). Redis joins once `services/queue.py` has a client. |
| Graph metrics *(Phase 8)* | Custom timing decorators | Per source: `extract_ms`, `resolve_ms`, `graph_upsert_ms`, `community_ms`, `entities_extracted`, `relations_extracted`, `entities_merged`. Per query: `graph_traverse_ms`, `anchor_entities`, `subgraph_size`. Extraction token counts are logged explicitly — it is the one component whose cost scales with corpus size. |
| Graph readiness *(Phase 8)* | `/ready` reports Neo4j as a **non-blocking** dependency | Neo4j down → `{"neo4j": "degraded"}` with an overall 200, because vector retrieval still works. Only PostgreSQL, Qdrant, and Redis can produce a 503. |

### 8.3 Cost Accounting

Every call to a text-generating model is recorded: what it cost, how long it took, and which step of the pipeline caused it. Without this, "the LLM bill is too high" cannot be answered with anything better than a guess about which operation is responsible, and the cost budget in `evaluation.md` §10 stays an estimate forever.

**One door.** All LLM invocation goes through a single wrapper, `rag/llm/client.py`. Nothing else in the codebase touches a provider SDK or a LangChain chat model directly. That constraint is what makes coverage structural rather than a rule someone has to remember at each new call site — a component that forgets to report usage cannot exist, because it has no way to reach a model without the wrapper.

```python
# rag/llm/schemas.py
class LLMUsage(BaseModel):
    operation: Literal[
        "query_rewrite", "hyde", "generate", "summarize",
        "deep_search", "graph_extract", "judge",
    ]
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cost_usd: Decimal | None            # None = model absent from the price table
    pricing_version: str | None
    latency_ms: int
    status: Literal["ok", "error"]
    error_type: str | None = None
    attempt: int = 1


class UsageSink(Protocol):
    def record(self, usage: LLMUsage) -> None: ...


class ListUsageSink:
    """Default sink: accumulates in memory for the life of one request or job."""

    def __init__(self) -> None:
        self.records: list[LLMUsage] = []

    def record(self, usage: LLMUsage) -> None:
        self.records.append(usage)
```

```python
# rag/llm/client.py
class LLMClient:
    def __init__(
        self,
        model: BaseChatModel,
        provider: str,
        model_name: str,
        sink: UsageSink | None = None,      # None → usage is logged but not collected
    ): ...

    async def invoke(self, operation: str, messages, attempt: int = 1, **kwargs):
        t0 = perf_counter()
        try:
            response = await self._model.ainvoke(messages, **kwargs)
        except Exception as exc:
            self._emit(operation, usage=None, t0=t0, attempt=attempt, error=exc)
            raise
        self._emit(operation, usage=response.usage_metadata, t0=t0, attempt=attempt)
        return response
```

`_emit` does three things and never raises: it prices the call from the table, writes a `structlog` line, and calls `sink.record()`. A failure inside cost accounting must not fail the request that triggered it — a swallowed exception there costs one ledger row, while a propagated one costs the user their answer. The `try/except` around the provider call exists so that a failed call is still recorded: it consumed input tokens and was billed.

**Pricing is code, not configuration.** `rag/llm/pricing.py` holds a literal table in USD per 1M tokens, stamped with a version date:

```python
PRICING_VERSION = "2026-08-01"

PRICING: dict[str, ModelPrice] = {
    "gpt-4o-mini":       ModelPrice(input=0.15, cached_input=0.075, output=0.60),
    "claude-sonnet-4-5": ModelPrice(input=3.00, cached_input=0.30,  output=15.00),
    "llama3.1:8b":       ModelPrice(input=0.0,  cached_input=0.0,   output=0.0),   # local
}
```

Prices in `.env` would drift silently between environments and could not be unit-tested; in code they are reviewed, diffed, and pinned by `pricing_version` to the rows they produced, so a price change does not retroactively rewrite history. An unknown model produces `cost_usd = None` plus a warning log — token counts are still recorded, and the gap surfaces as `unpriced_calls` in the usage report instead of hiding behind a confidently wrong number. Local models are priced at zero explicitly, which is a different fact from "unknown" and is stored as one.

**Persistence belongs to the caller.** `rag/` may not import `sqlalchemy` (§3.1), so it never writes the ledger — it only produces `LLMUsage` objects and hands them to whatever sink the caller supplied. Each entry point owns the write:

| Caller | When it persists | Ledger linkage |
|---|---|---|
| `POST /notebooks/{id}/chat` | After the SSE stream closes — usage metadata only arrives on the provider's final chunk | `notebook_id` + `message_id` |
| `POST /notebooks/{id}/summary` | On stream close | `notebook_id` |
| Ingestion / graph worker | On job completion or failure, alongside the job status update | `notebook_id` + `job_id` |
| `eval/`, `scripts/` | Never — neither may touch the database (§3.1). The eval harness aggregates usage into its run result file instead (`evaluation.md` §8.2) | — |

Rows are batch-inserted once per request or job rather than one at a time, so a five-call query costs one round trip. Streaming is the subtle case: a client that disconnects mid-stream still produced a call the provider will bill, so the wrapper records it with whatever token counts were reported before the disconnect.

**Deliberately out of scope for now.** Embeddings and reranking are not tracked. Both run locally by default (Ollama, bge) and cost nothing, so a ledger row per embedded chunk would be a large amount of writing to record zeros. When either moves to a hosted provider, each becomes one more `operation` value and a second wrapper of the same shape — the table does not change. Prompt and completion text are never written to the ledger or to the log line.

### 8.4 Testing Strategy

```
tests/
├── unit/                              # Fast, no external dependencies
│   ├── rag/
│   │   ├── test_chunkers.py           # Deterministic: input text → expected chunks
│   │   ├── test_loaders.py            # Mock file I/O, verify structural extraction
│   │   ├── test_query_rewriter.py     # Mock LLM, verify prompt construction
│   │   ├── test_verifier.py           # Mock embeddings, verify threshold logic
│   │   ├── test_rrf_fusion.py         # Pure function: ranked lists → fused scores
│   │   ├── test_llm_pricing.py        # Pure function: token counts → cost; unknown model → None
│   │   ├── test_llm_client.py         # Fake sink: assert one LLMUsage per call, incl. on provider error
│   │   ├── test_graph_extractor.py    # ◇ P8: mock LLM, assert evidence_chunk_ids always populated
│   │   └── test_entity_resolver.py    # ◇ P8: mock embeddings, assert merge/no-merge at threshold
│   ├── api/
│   │   ├── test_routes.py             # Mock rag/ services, verify HTTP contracts
│   │   ├── test_auth_verifier.py      # Locally generated keypairs: expired, wrong aud/iss, bad signature
│   │   ├── test_auth_dependencies.py  # The 401/403/404 matrix, admin bypass, JIT provisioning,
│   │   │                              #   bootstrap-admin promotion, last-active-admin lockout
│   │   └── test_admin_audit.py        # Row written on cross-user access, NOT written on own-resource access
│
├── integration/                       # Requires Docker services running
│   ├── test_ingestion_e2e.py          # Upload → queue → worker → chunks in Qdrant
│   ├── test_retrieval_e2e.py          # Seed Qdrant → query → verify ranked results
│   ├── test_deep_search_e2e.py        # Web search → select → ingest → verify
│   ├── test_tenant_isolation_e2e.py   # Two users: notebooks, sources, chat, usage — none visible across
│   ├── test_graph_build_e2e.py        # ◇ P8: completed source → graph job → nodes+edges in Neo4j
│   └── test_graph_retrieval_e2e.py    # ◇ P8: seeded graph → multi-hop query → expected evidence chunks
│
└── conftest.py
    # Fixtures:
    # - test_db: isolated PostgreSQL schema per test (or transaction rollback)
    # - test_qdrant: ephemeral collection per test
    # - test_redis: flush between tests
    # - mock_llm: deterministic LLM responses for reproducible tests
    # - mock_embeddings: fixed vectors for deterministic similarity
    # - test_neo4j: ◇ P8 — ephemeral database per test, dropped on teardown
```

### 8.5 Security Considerations

| Concern | Current Scope | Production Path |
|---|---|---|
| Authentication | Firebase-issued RS256 ID token, verified locally against cached public keys on every request (§5.6). No password, no session, no login endpoint in this codebase | Unchanged. The verifier is an interface, so swapping identity providers is one implementation file |
| Authorization | `users.role` in PostgreSQL, enforced by three dependencies; ownership via `notebooks.user_id` at a single choke point (D18) | Add per-notebook sharing (a `notebook_members` join table) if collaboration lands; the choke point is where it would go |
| Admin reach | Admin passes every ownership check and can read any content (D19) | Unchanged, but pair it with alerting on `admin_actions` volume and a periodic review of `bootstrap_admin_emails` |
| Audit trail | Every cross-user admin action writes an `admin_actions` row; `ON DELETE RESTRICT` on the acting admin; no delete route exists | Ship the log off-box (append-only store or SIEM) so a database compromise cannot rewrite it |
| Resource enumeration | Unreachable resources return `404`, never `403` (D20) | Unchanged |
| Token revocation | `users.is_active` checked per request — immediate. Firebase-side disable lags by up to the token TTL (≤1h) | Set both; optionally enable `check_revoked` at the cost of a round trip per request |
| Privilege lockout | Admins cannot demote themselves; the last active admin cannot be demoted (§6.2) | Unchanged |
| File upload validation | Type check + size limit (50MB) | Add virus scanning (ClamAV), stricter MIME validation |
| SQL injection | Prevented by SQLAlchemy ORM | No raw SQL queries anywhere |
| Cypher injection *(Phase 8)* | All Cypher uses parameterized queries (`$notebook_id`, `$entities`); no string interpolation of user input, including entity names | Same rule; additionally never expose a raw-Cypher endpoint to clients |
| Graph data isolation *(Phase 8)* | Every node carries `notebook_id`; every query is scoped by it, and the notebook is ownership-checked before the query runs (D18) | Unchanged — `user_id` scoping in Cypher would duplicate a check already made upstream |
| CORS | Permissive in dev | Lock to specific frontend origin in production |
| Rate limiting | None | Add slowapi or a Redis-based limiter, keyed on `user.id` rather than IP — which auth is what makes possible |
| Secrets | `.env` file (gitignored), including the Firebase service account path | Vault / cloud secrets manager. The service account JSON is the highest-value secret in the system — it is the only credential that can mint identity |
| Cost ledger contents | `llm_calls` stores counts and money only — never prompt or completion text (§8.3) | Unchanged; the rule is what makes the ledger safe to export to a billing dashboard |

---

### 8.6 Human Gates in Pipelines

Some pipeline decisions are deliberately not the system's to make alone. The mechanism is **END-based**: a gate node applies a safe default, records the decision point, and routes to `END`. Runs never suspend, and no LangGraph checkpointer is used anywhere in this codebase. The rationale, the taxonomy of gate types, and the resume contract live in `hitl.md` §6 — this section states only what an implementer must not get wrong.

**Gate node contract.** Every gate node performs three steps in this order, and the order *is* the specification:

```python
async def gate_node(state: PipelineState) -> PipelineState:
    # A gate node NEVER blocks, awaits a human, or raises.
    #
    # 1. Apply the safe default to `state` - the run must be complete and
    #    usable even if nobody ever opens the queue.
    # 2. Record a review_tasks row with the DOMAIN facts needed to act later.
    #    Never a serialized graph state.
    # 3. Return, routing to END.

    state = apply_safe_default(state)             # 1

    task_id = await self.review_sink.enqueue(     # 2
        task_type="entity_merge",
        notebook_id=state["notebook_id"],
        payload_json={"left": ..., "right": ..., "score": ...},
        payload_version=1,
        resume_entry="merge_entities",            # node the corrective run starts at
    )

    state["pending_task_ids"].append(task_id)
    return state                                  # 3 - conditional edge to END
```

**The dependency rule still holds.** `src/rag/` must not import `src/models/` (§3.1), so a gate node emits its task through an injected `ReviewTaskSink` protocol — the same shape as `LLMClient` producing `LLMUsage` for the caller to persist (D14). The engine describes a decision point; the service layer stores it.

**Resume path.** `POST /review/tasks/{id}/resolve` moves the row `open → resolved` in one conditional `UPDATE ... WHERE status = 'open'`, and only the transaction that actually moved it enqueues an ARQ corrective job (§5.4). The endpoint returns `202` — the decision is recorded, not yet applied. The worker rebuilds an initial state from `payload_json` plus `resolution_json` and invokes the graph at `resume_entry`.

**Version handling.** A worker that does not recognize `payload_version` moves the row to `expired` and stops. It never guesses. That is affordable precisely because step 1 already applied a default that is correct-if-unreviewed.

| Rule | Consequence if broken |
|---|---|
| The default is applied *before* `END`, never after resume | An unreviewed queue silently changes system behavior — the exact failure this design exists to prevent |
| `payload_json` holds domain facts only | Renaming a `TypedDict` field strands every open row |
| Resolve is a single conditional `UPDATE` | A retried request merges the same entity pair twice |
| Label-only task types carry `resume_entry = NULL` | Someone builds a resume path for a decision that must not change stored state |

---

## 9. Data Flow Summary

### 9.1 Upload & Ingest (Write Path)

```
User uploads PDF via React UI
  │
  ├─ React: POST /api/v1/notebooks/{id}/sources (multipart)
  │        Authorization: Bearer <firebase_id_token>
  │
  ├─ FastAPI route handler:
  │   ├─ owned_notebook dependency:
  │   │   ├─ Verify token signature vs cached public keys (no network call)
  │   │   ├─ SELECT users WHERE firebase_uid = sub  → role, is_active
  │   │   └─ Check notebook.user_id == user.id  (admin bypasses + audits)
  │   ├─ Validate file type + size
  │   ├─ Compute SHA-256 content_hash
  │   ├─ Check (notebook_id, content_hash) uniqueness in PostgreSQL
  │   ├─ Store file → MinIO: {notebook_id}/{source_id}/{filename}
  │   ├─ INSERT source record (status: "pending")
  │   ├─ INSERT ingestion_job record (status: "queued")
  │   ├─ Enqueue job → ARQ/Redis
  │   └─ Return 202 { source_id, status: "pending" }
  │
  ├─ React: starts polling GET /api/v1/sources/{id} every 2s
  │
  ├─ ARQ Worker picks up job:
  │   ├─ UPDATE source status → "processing"
  │   ├─ Download file from MinIO to /tmp
  │   ├─ Call IngestionService.ingest(file_path, metadata):
  │   │   ├─ PdfLoader.load() → LoadedDocument
  │   │   ├─ StructuralChunker.chunk() → Chunk[]
  │   │   ├─ EmbeddingService.embed_batch() → vectors
  │   │   └─ QdrantVectorStore.upsert() → done
  │   ├─ UPDATE source status → "completed", chunk_count = N
  │   └─ Clean up temp file
  │
  └─ React: poll sees status "completed", updates source panel
```

### 9.2 Question & Answer (Read Path)

```
User types question in React chat UI
  │
  ├─ React: POST /api/v1/notebooks/{id}/chat (Accept: text/event-stream)
  │
  ├─ FastAPI route handler:
  │   ├─ Validate notebook exists
  │   ├─ Load chat history from PostgreSQL (if session_id provided)
  │   ├─ Create ListUsageSink() — collects every LLM call made below
  │   ├─ Call RetrievalPipeline.retrieve():
  │   │   ├─ QueryRewriter.rewrite() → [hypothetical_doc] or [query1, query2, query3]
  │   │   ├─ HybridSearch.search() per query → candidate chunks (dense + sparse + RRF)
  │   │   ├─ Reranker.rerank() → top-k ranked chunks
  │   │   └─ Return RetrievalResult
  │   ├─ Call GenerationService.generate_answer(stream=True):
  │   │   ├─ Build prompt: system + retrieved chunks + chat history + user query
  │   │   ├─ Stream LLM tokens → yield SSE "token" events
  │   │   ├─ Parse citations from structured output
  │   │   ├─ CitationVerifier.verify() → flag unverified claims
  │   │   └─ Yield SSE "citation" events + final "done" event
  │   ├─ Persist ChatMessage to PostgreSQL (after stream completes)
  │   └─ Batch-insert sink.records into llm_calls, linked to that message_id (§8.3)
  │
  └─ React: renders tokens as they arrive, renders citation chips after "citation" events
```

### 9.3 Graph Build (Write Path) *(Phase 8 — planned)*

```
Source reaches status "completed" (end of §9.1)
  │
  ├─ Ingestion worker checks notebooks.graph_enabled
  │   └─ false → stop here. Nothing below runs. This is today's behavior.
  │
  ├─ true → INSERT graph_job (status: queued), enqueue on the "graph" queue
  │
  ├─ Graph worker picks up job:
  │   ├─ UPDATE sources.graph_status → "processing"
  │   ├─ Scroll all chunks for source_id from Qdrant (text + metadata)
  │   ├─ GraphExtractor.extract(chunks, batch_size=5):
  │   │   ├─ LLM structured output → entities[] + relations[]
  │   │   └─ Drop any relation without evidence_chunk_ids
  │   ├─ EntityResolver.resolve(entities, notebook_id):
  │   │   ├─ Exact match on normalized_name → reuse node
  │   │   ├─ Embedding similarity ≥ 0.92 → merge, append alias
  │   │   └─ Otherwise → new canonical entity
  │   ├─ Neo4jGraphStore MERGE (idempotent):
  │   │   ├─ :Notebook, :Source, :Chunk nodes (IDs mirror PostgreSQL/Qdrant)
  │   │   ├─ :Entity nodes + :MENTIONS edges (chunk → entity)
  │   │   └─ :RELATED_TO edges carrying evidence_chunk_ids
  │   ├─ If no other graph jobs pending for this notebook:
  │   │   ├─ GDS Leiden over the :Entity/:RELATED_TO projection
  │   │   ├─ MERGE :Community nodes + :IN_COMMUNITY / :PARENT_OF edges
  │   │   └─ LLM summarizes each community → Community.summary
  │   └─ UPDATE sources.graph_status → "completed", entity_count = N
  │
  └─ React: graph panel becomes available for this notebook
```

The critical property: **everything above runs after the source is already searchable.** A graph job that fails, times out, or is never enqueued leaves the system in exactly its Phase 1–7 state.

### 9.4 Graph-Augmented Q&A (Read Path) *(Phase 8 — planned)*

```
Same as §9.2 through "Load chat history", then:

  ├─ RetrievalPipeline.retrieve() with retrieval_mode = "hybrid":
  │   ├─ QueryRewriter.rewrite()                    ← unchanged
  │   ├─ HybridSearch.search() → vector candidates  ← unchanged
  │   ├─ GraphRetriever.retrieve():                 ← NEW, runs concurrently
  │   │   ├─ Resolve anchor entities from query + top vector chunks
  │   │   ├─ Cypher: k-hop neighborhood around anchors, scoped by notebook_id
  │   │   ├─ Collect evidence chunks from :MENTIONS and RELATED_TO edges
  │   │   └─ Return ScoredChunk[] (same type as the vector path)
  │   │       └─ On Neo4jError: log warning, return [] — query continues
  │   ├─ RRF fusion across vector + graph candidate lists (graph_weight)
  │   ├─ Reranker.rerank() → top-k                  ← unchanged
  │   └─ Return RetrievalResult
  │
  └─ Generation + CitationVerifier                  ← entirely unchanged
```

Graph candidates enter as ordinary `ScoredChunk` objects, so generation, citation extraction, and verification need no knowledge that a graph exists. That is the whole point of returning chunks rather than triples: the grounding guarantee is preserved for free, and a graph-sourced claim is verified against verbatim text exactly like a vector-sourced one.

---

## 10. Phase 8 Rollout Plan *(planned)*

The order below is chosen so every step is independently shippable and reversible. See Proposal §9 for the motivation and the kill criterion.

| Step | Work | Reversible By |
|---|---|---|
| 1 | Add Neo4j to Docker Compose; add config block; add `/ready` non-blocking probe | Removing the service |
| 2 | Alembic migration: `sources.graph_status`, `sources.entity_count`, `notebooks.graph_enabled`, `graph_jobs` table | Down-migration; columns are additive and nullable/defaulted |
| 3 | `rag/graph/schema.py` + `store.py` + constraint bootstrap; mirror `:Notebook`/`:Source`/`:Chunk` on ingestion | Dropping the database |
| 4 | `extractor.py` + `resolver.py` + `graph_worker.py`, gated by `graph_enabled = false` default | Feature flag |
| 5 | `community.py` (GDS Leiden + summaries) | Skipping global mode |
| 6 | `retriever.py` + `retrieval_mode` in `RetrievalConfig`, default still `"vector"` | Config default |
| 7 | `eval/dataset/multihop_qa.jsonl` + A/B run: vector vs. hybrid | — |
| 8 | Graph explorer UI + clickable evidence edges | Frontend flag |
| 9 | **Decision point:** flip the default to `hybrid` only if the A/B clears the bar in Proposal §9.6 | Config default |

**Rollback story:** at every step, `graph_enabled = false` returns the system to Phase 7 behavior with no data loss, because the graph holds no information that does not already exist in PostgreSQL, Qdrant, or object storage.

---

## 11. Decision Log

Key architectural decisions and their rationale, for interview reference.

| # | Decision | Alternatives Considered | Why This Choice |
|---|---|---|---|
| D1 | ARQ over Celery for job queue | Celery, Dramatiq, Huey | ARQ is async-native (matches FastAPI), uses Redis directly (already in stack), minimal config. Celery is more battle-tested but brings broker complexity we don't need at portfolio scale. |
| D2 | PostgreSQL over SQLite for relational state | SQLite, MongoDB | PostgreSQL supports concurrent writes from API + worker processes, has JSONB for flexible metadata, and Alembic migrations work seamlessly. SQLite would block under concurrent access. |
| D3 | MinIO over filesystem for object storage | Local filesystem, direct S3 | MinIO is S3-compatible (production path is a config change, not a code change), runs in Docker, and provides a web console for debugging. Filesystem works but doesn't simulate production behavior. |
| D4 | Deterministic chunk point IDs (UUID5) | Random UUIDs, hash-based IDs | UUID5(namespace, source_id + chunk_index) ensures re-ingesting the same source overwrites existing points instead of creating duplicates. Critical for idempotent ingestion. |
| D5 | LangGraph for retrieval pipeline | Plain async functions, LangChain LCEL | LangGraph gives named nodes and edges (visible in LangGraph Studio), conditional routing (skip rerank if <5 candidates), and state snapshots for debugging. LCEL is less transparent for multi-step flows. |
| D6 | Embedding similarity as default verification | LLM-as-judge only, skip verification | Fast enough for real-time (~50ms), zero cost, catches obvious hallucinations. LLM-as-judge is reserved for eval pipeline where accuracy matters more than latency. |
| D7 | Per-notebook Qdrant collections | Single collection with payload filters | Stronger data isolation, simpler deletion (drop collection), no filter overhead on every search. Trade-off: more collections to manage, but at portfolio scale (≤20 notebooks) this is irrelevant. |
| D8 | SSE over WebSockets for streaming | WebSocket, long polling | SSE is simpler for unidirectional server→client streaming (which is all we need for LLM tokens). Native browser support via EventSource. WebSockets would be needed if we added collaborative features. |
| D9 *(P8)* | Neo4j for the graph layer | ArangoDB, Memgraph, recursive CTEs on PostgreSQL, Qdrant payload filters | Neo4j gives native multi-hop traversal in Cypher plus the GDS library's Leiden implementation, which is the algorithmic core of global GraphRAG. Doing this on PostgreSQL means hand-rolling community detection and writing unreadable recursive CTEs; Memgraph is faster but has a thinner ecosystem to lean on for a solo build. |
| D10 *(P8)* | Neo4j **alongside** Qdrant, not replacing it | Neo4j 5 native vector index for everything, Qdrant-only with payload graph emulation | Neo4j's vector index is capable but Qdrant's hybrid dense+sparse search with RRF is stronger, and it is already the tuned, evaluated path. Consolidating would trade a measured component for an unmeasured one to save one container. The two stores join on the deterministic chunk ID (D4). |
| D11 *(P8)* | Graph build as a separate job on a separate queue | Extra step inside the existing ingestion pipeline | Extraction is LLM-bound and roughly an order of magnitude slower than embedding. Inline, it would delay the moment a source becomes searchable and would let an extraction failure mark a perfectly good source as failed. Separate jobs also make graph rebuild on existing notebooks a normal operation rather than a re-upload. |
| D12 *(P8)* | Graph retrieval returns `ScoredChunk`, not triples | Feed extracted triples directly into the prompt | Returning chunks means generation, citation, and verification are untouched, and every graph-derived claim is still grounded in verbatim text. Injecting triples would create a second, unverifiable evidence channel — precisely the hand-waving this project exists to avoid. |
| D13 *(P8)* | Single Neo4j database scoped by `notebook_id` | Per-notebook database (mirroring D7's per-notebook Qdrant collections) | Multi-database is an Enterprise feature in Neo4j, and Community has no cheap per-notebook drop. An indexed `notebook_id` property is the idiomatic model; deletion is a scoped `DETACH DELETE`. Consciously inconsistent with D7 because the constraint differs. |
| D14 | Cost captured in one `LLMClient` wrapper, persisted by the caller | Per-call-site accounting; a callback registry; an ambient `contextvars` collector | Routing every provider call through one wrapper makes coverage a property of the structure instead of per-site discipline, and keeping the DB write in the caller preserves the dependency rule (§3.1) — `rag/` produces `LLMUsage` objects and stays ignorant of PostgreSQL. `contextvars` would avoid threading a sink through constructors, but hides the dependency and leaks across concurrent asyncio tasks, which is exactly the class of bug a portfolio project should not be defending in an interview. |
| D15 | Model prices live in code with a `PRICING_VERSION` stamp | Prices in `.env`; prices in a DB table; no cost math, tokens only | Prices in code are reviewable, diffable, and unit-testable, and the version stamp on every row keeps historical spend interpretable after a price change. Env vars drift silently between environments; a DB table adds a migration for data that changes a few times a year. Recording tokens without cost pushes the same arithmetic onto every consumer of the data. |
| D16 | Firebase Authentication for identity | Hand-rolled OAuth2 with Authlib, Auth0, Supabase Auth, Clerk | Social login is a solved problem with a long tail of correctness details — provider quirks, account linking, email verification, token rotation, revocation. Building it demonstrates willingness to rebuild commodity infrastructure, which is a portfolio liability rather than an asset. Firebase's free tier covers this project's entire scope, its client SDKs own the popup and redirect flows, and the server integration is a signature check against a public key set. Auth0 is equivalent with a smaller free tier; Supabase Auth would drag in a second PostgreSQL. |
| D17 | Role lives in `users.role`, not in a Firebase custom claim | Custom claims only; claims as a cache over the DB | A claim is baked into a token that lives up to an hour, so a demotion does not take effect until the client refreshes — a revoked admin stays an admin for up to 60 minutes. Writing a claim also needs an Admin SDK call inside an admin action, turning a local transaction into a distributed one. The DB lookup it avoids costs about a millisecond and returns `is_active` in the same row, which is the project's own immediate revocation switch. Caching the role in both places buys ~0.3ms and adds a way for two sources of truth to disagree. |
| D18 | Ownership enforced once, at the notebook boundary | `user_id` on every table; row-level security in PostgreSQL; a filter in every Qdrant query | Every store is already keyed by `notebook_id` — sources, jobs, chat, `llm_calls`, the per-notebook Qdrant collection (D7), the storage prefix, and every graph node (D13). Proving ownership of the notebook secures the whole subtree, so one column and one dependency replace a check in every query. Worth naming because it was not planned: per-notebook isolation was chosen for deletion simplicity, and it happened to be the exact shape multi-tenancy needed. A design built on one shared collection with payload filters would be adding a user filter to every search call instead. |
| D19 | Admin is a superuser with a mandatory audit trail | Metadata-only admin (no content access); superuser with no logging | A metadata-only admin cannot do the job: diagnosing a failed ingestion means reading the source, and an admin who can delete a notebook can already destroy its contents. Documenting a boundary the first support request would break is worse than not having one. The price of that reach is `admin_actions` — every action against a resource the admin does not own is recorded, with `ON DELETE RESTRICT` on the actor and no delete route. Actions on their own notebooks write nothing, because a log that records ordinary work stops being read, and a log nobody reads is not a control. |
| D20 | Unreachable resources return `404`, never `403` | `403 Forbidden` on someone else's notebook | `403` confirms the resource exists, turning a UUID probe into an enumeration oracle. `404` makes "no such notebook" and "not yours" indistinguishable. `403` is kept for cases where the caller is already known to be inside the blast radius — a disabled account, or a non-admin calling `/admin/*` — where there is nothing left to leak. The rule gets an explicit test, because it is exactly the kind of property a later refactor quietly converts back into a `403`. |
| D21 | Human gates end the run (END-based HITL); no LangGraph checkpointer | `interrupt()` + `AsyncPostgresSaver` + `Command(resume=...)`; blocking a worker on a queue read | Under `interrupt()` the safe default is code sitting *after* the pause, so a run nobody resumes never applies it — "the queue is never blocking" degrades into a promise the implementer must remember to keep. An END gate applies the default before the graph may terminate, making the property structural. It also keeps pending state in `review_tasks` behind `src/models/` rather than in a parallel checkpoint store holding serialized engine internals, which would invert the dependency rule (§3.1), and it means a graph refactor cannot strand rows written by an older build. The cost is real and accepted: pre-gate work is discarded and redone by the corrective run (`hitl.md` §6.6), so gates are placed where upstream work is cheap to repeat. |

---

*This document is maintained alongside the codebase. When implementation diverges from this spec, update the spec — it's the source of truth for architecture discussions and interview prep.*