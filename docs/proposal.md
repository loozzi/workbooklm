# Project Proposal: WorkbookLM — NotebookLM-Style RAG System

> **Version:** 1.1  
> **Author:** Nguyen Quang Thao 
> **Date:** August 2026  
> **Status:** In Development

> **Changelog v1.1** — Added the planned knowledge-graph layer (Neo4j / GraphRAG) as a future direction: new Section 9, Phase 8 milestone, stack and cost lines, and associated risks. Everything graph-related is explicitly **planned**, not part of the current build.

---

## 1. Executive Summary

WorkbookLM is an advanced Retrieval-Augmented Generation (RAG) system inspired by Google's NotebookLM. It enables users to create personal knowledge notebooks, ingest heterogeneous documents (PDFs, web pages, plain text), and interact with their content through grounded Q&A with inline citations, auto-generated summaries, and audio overviews.

Unlike tutorial-grade RAG demos, WorkbookLM is engineered for production-level retrieval quality: source-aware chunking, hybrid search with reranking, citation verification, and a measurable evaluation framework. Every design decision is defensible in a technical interview context.

**Primary objective:** Demonstrate advanced RAG engineering capabilities — from document processing to retrieval pipeline design to grounded generation — as a portfolio artifact that reflects real-world system design thinking.

---

## 2. Personal Context & Motivation

### 2.1 Who Am I

A backend-focused engineer with hands-on experience across the modern AI application stack:

- **Orchestration:** LangChain, LangGraph (agentic pipelines, multi-step reasoning)
- **Infrastructure:** FastAPI, Qdrant, Ollama, Docker
- **Frontend:** ReactJS, Vite, Tailwind CSS, Redux Toolkit
- **LLMOps:** Prompt engineering, evaluation pipelines, retrieval optimization

### 2.2 Why This Project

| Gap in the Portfolio | How WorkbookLM Fills It |
|---|---|
| Most RAG demos are single-doc, single-strategy toy examples | Multi-document, multi-format system with source-aware processing |
| Retrieval quality is rarely measured | First-class eval framework with precision/recall@k and citation faithfulness |
| Citation and grounding are hand-waved | Explicit claim → source verification step before returning answers |
| Architecture is usually monolithic | Clean separation: `rag/` engine (framework-agnostic) vs. `api/` interface layer |

### 2.3 Target Audience for the Portfolio

- Engineering hiring managers evaluating system design maturity
- Technical interviewers assessing RAG-specific depth (chunking strategy tradeoffs, retrieval pipeline design, evaluation methodology)
- Potential collaborators or open-source contributors

---

## 3. Use Cases

### 3.1 Primary Use Cases

#### UC-1: Multi-Document Knowledge Notebook

**Actor:** End user (researcher, student, analyst)  
**Flow:**
1. User creates a new notebook with a name and optional description.
2. User uploads multiple documents: PDFs, web URLs, plain text files.
3. System ingests each document using source-aware chunking, preserving structure and metadata.
4. User sees a source panel listing all ingested documents with status indicators.

**Acceptance Criteria:**
- Support PDF (with heading/table awareness), web pages (with boilerplate stripping), and plain text.
- Each chunk carries: `source_id`, `source_type`, `section_path`, `page_number` (PDF), `url` (web), `chunk_index`.
- Ingestion is idempotent — re-uploading the same document does not create duplicates.

#### UC-2: Deep Search for Internet Sources

**Actor:** End user  
**Flow:**
1. User enters a research topic or query within their notebook.
2. System performs a deep web search — crawling and ranking relevant documents from the internet (articles, papers, documentation, blog posts).
3. System presents a list of discovered sources with previews (title, snippet, URL, relevance score).
4. User reviews the results and selects which sources they want to add to their notebook.
5. Selected sources are fetched, parsed (web page loader with boilerplate stripping), chunked, and ingested into the notebook like any other document.

**Acceptance Criteria:**
- Search results are ranked by relevance to the user's query, not just raw search engine ordering.
- User has full control over which sources are added — nothing is auto-ingested without explicit selection.
- Each ingested web source carries full metadata: `url`, `title`, `fetch_timestamp`, `domain`.
- Duplicate detection prevents re-adding a URL that already exists in the notebook.
- Graceful handling of unreachable URLs, paywalled content, or non-parseable pages (clear status feedback per source).

#### UC-3: Grounded Q&A with Inline Citations

**Actor:** End user  
**Flow:**
1. User types a natural language question scoped to their notebook.
2. System rewrites the query (HyDE or multi-query), performs hybrid search (dense + BM25 with RRF fusion), reranks with a cross-encoder, and retrieves top-k chunks.
3. LLM generates an answer with `{claim, source_chunk_id}` pairs.
4. A verification step checks each claim is actually supported by the cited chunk.
5. User receives the answer with clickable inline citations pointing back to source documents and locations.

**Acceptance Criteria:**
- Every factual claim in the response must link to a specific source chunk.
- Unsupported claims are either dropped or flagged, never silently passed through.
- Answers stream via SSE for responsive UX.

#### UC-4: Auto-Generated Notebook Summary

**Actor:** End user  
**Flow:**
1. User requests a summary of their entire notebook or a subset of sources.
2. System performs a map-reduce or hierarchical summarization across relevant chunks.
3. Summary is returned with citation references to the underlying sources.

**Acceptance Criteria:**
- Summary covers key themes across all ingested sources, not just the first document.
- Citations allow the user to drill into the original content.

#### UC-5: Audio Overview (Stretch Goal)

**Actor:** End user  
**Flow:**
1. User requests an audio overview of their notebook.
2. System generates a conversational script from the notebook content.
3. TTS pipeline converts the script to audio.
4. User can listen to the overview in-browser.

**Acceptance Criteria:**
- Audio is generated from an existing FastAPI TTS pipeline.
- Script is coherent, covers major themes, and maintains a conversational tone.

### 3.2 Secondary / Internal Use Cases

| ID | Use Case | Description |
|---|---|---|
| UC-6 | CLI-based retrieval | Run the full retrieval pipeline from a CLI script without the API layer — validates the `rag/` engine is framework-agnostic. |
| UC-7 | Eval pipeline execution | Run precision/recall@k and citation faithfulness evaluations against `eval/dataset/qa_pairs.jsonl` to measure the impact of any retrieval or chunking change. |
| UC-8 | Source management | Delete or replace individual sources within a notebook, triggering chunk re-indexing. |

---

## 4. System Architecture

### 4.1 High-Level Architecture

```
┌──────────────────────────────────────────────────────────────┐
│                      Frontend (React)                        │
│          Notebook UI · Chat · Source Panel · Audio            │
└───────────────────────┬──────────────────────────────────────┘
                        │ REST + SSE
┌───────────────────────▼──────────────────────────────────────┐
│                    API Layer (FastAPI)                        │
│               src/api/ — thin route handlers                 │
│             depends on rag/ via dependencies.py              │
└──┬──────────────┬──────────────┬─────────────────────────────┘
   │              │              │
   │ sync calls   │ enqueue      │ read/write
   │ (query path) │ (ingest path)│ (CRUD)
   │              │              │
   │      ┌───────▼────────┐  ┌──▼──────────────────┐
   │      │   Job Queue    │  │    PostgreSQL        │
   │      │   (ARQ/Redis)  │  │                      │
   │      │                │  │  notebooks           │
   │      │  pending       │  │  sources (status,    │
   │      │  processing    │  │    content_hash,     │
   │      │  completed     │  │    error_message)    │
   │      │  failed        │  │  ingestion_jobs      │
   │      └───────┬────────┘  │    (state, retries,  │
   │              │           │     started_at,      │
   │              │           │     completed_at)    │
   │      ┌───────▼────────┐  │  chat_history        │
   │      │  Async Worker  │  └──────────▲───────────┘
   │      │  (background)  │             │
   │      │                ├─────────────┘
   │      │  • pick job    │  update status
   │      │  • load file   │
   │      │  • run ingest  │
   │      │  • retry on    │
   │      │    failure     │
   │      └───────┬────────┘
   │              │ calls into rag/
   │              │
┌──▼──────────────▼────────────────────────────────────────────┐
│                   RAG Engine (src/rag/)                       │
│  ┌─────────────┐  ┌──────────────┐  ┌──────────────────┐    │
│  │  Ingestion   │  │  Retrieval   │  │   Generation     │    │
│  │  Pipeline    │  │  Pipeline    │  │   + Verification │    │
│  └──────┬──────┘  └──────┬───────┘  └────────┬─────────┘    │
│         │                │                   │               │
│  ┌──────▼──────┐  ┌──────▼───────┐  ┌────────▼─────────┐    │
│  │  Chunkers   │  │ Query Rewrite│  │  Citation        │    │
│  │  (per type) │  │ Hybrid Search│  │  Verification    │    │
│  │  Metadata   │  │ Reranker     │  │  Grounding Check │    │
│  └─────────────┘  └──────────────┘  └──────────────────┘    │
└──────┬───────────────────┬───────────────────┬───────────────┘
       │                   │                   │
  ┌────▼─────┐  ┌──────────▼──┐  ┌─────────────▼──┐
  │  Qdrant  │  │   Ollama    │  │    LLM API     │
  │ (Vector) │  │ (Embeddings)│  │ (Any provider) │
  └──────────┘  └─────────────┘  └────────────────┘

  ┌──────────────────────┐   ┌ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ┐
  │   Object Storage     │     Neo4j (Phase 8)
  │   (MinIO / S3 / FS)  │   │  Knowledge Graph      │
  │                      │      Entities · Relations
  │  Original uploads    │   │  Communities          │
  │  stored by source_id │      Multi-hop traversal
  │  before processing   │   │  ── PLANNED ──        │
  └──────────────────────┘   └ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ─ ┘
```

**Why these three layers matter:**

The split between synchronous and asynchronous paths is the central design choice. The query path (retrieval + generation) is latency-sensitive and runs inline on the API request. The ingestion path (parsing a 50MB PDF, chunking, embedding hundreds of chunks) is long-running and must not block the API thread. Without a job queue and durable state, a failed ingestion is invisible — the user sees "uploaded" but gets no chunks in Qdrant, and there's no way to retry.

PostgreSQL holds the relational state that Qdrant cannot: notebook ownership, source metadata and processing status, ingestion job lifecycle (pending → processing → completed/failed with retry count), and chat history. This is what makes source status indicators, deduplication via `content_hash`, and "retry failed sources" possible.

Object storage (MinIO in dev, S3 in production) decouples upload acceptance from processing. The API stores the original file immediately on upload, returns a `source_id` to the frontend, and enqueues an ingestion job. The worker picks up the job later, reads the original from storage, and runs the full ingestion pipeline. If the worker crashes mid-processing, the original file is still safe — retry is straightforward.

### 4.2 Dependency Rule

```
src/rag/   ← core engine, zero web-framework imports
src/api/   ← depends on rag/, never the reverse
eval/      ← imports from rag/ directly for offline evaluation
scripts/   ← imports from rag/ for CLI usage
```

This is not cosmetic — it ensures the retrieval engine is testable, evaluable, and reusable without spinning up a web server.

### 4.3 Key Modules

| Module | Location | Responsibility |
|---|---|---|
| Document Loaders | `src/rag/ingestion/loaders/` | Parse PDF, web, text into raw content with metadata |
| Chunkers | `src/rag/ingestion/chunkers/` | Source-aware chunking (structural for PDF, boilerplate-strip for web, recursive for text) |
| Embedding Service | `src/rag/retrieval/embeddings.py` | Embed chunks via Ollama, manage dense + sparse representations |
| Retrieval Pipeline | `src/rag/retrieval/pipeline.py` | Query rewrite → hybrid search → RRF fusion → rerank |
| Generation | `src/rag/generation/` | LLM answer generation with `{claim, source_chunk_id}` output |
| Citation Verifier | `src/rag/generation/verifier.py` | Post-generation check: is each claim supported by its cited chunk? |
| Database Models | `src/models/` | SQLAlchemy models for notebooks, sources, ingestion_jobs, chat_history |
| Storage Service | `src/services/storage.py` | Abstraction over MinIO/S3/local filesystem for original file storage |
| Job Queue | `src/workers/ingestion_worker.py` | ARQ-based async worker: picks ingestion jobs, runs the rag/ pipeline, updates status in PostgreSQL |
| Eval Framework | `eval/` | Precision/recall@k, citation faithfulness, regression testing |
| API Routes | `src/api/routes/` | Thin FastAPI handlers — notebook CRUD, chat, source management, job status polling |
| Graph Extractor *(Phase 8)* | `src/rag/graph/extractor.py` | LLM-based entity + relationship extraction from chunks, with evidence chunk IDs attached to every fact |
| Graph Store *(Phase 8)* | `src/rag/graph/store.py` | Neo4j driver wrapper — idempotent MERGE of entities/relations, Cypher query surface |
| Graph Retriever *(Phase 8)* | `src/rag/graph/retriever.py` | Local (entity-anchored) and global (community-summary) graph retrieval, fused with vector results |

---

## 5. Technology Stack & Justification

| Layer | Technology | Why This Choice |
|---|---|---|
| **Language** | Python (backend), TypeScript (frontend) | Industry standard for ML/AI backends; React ecosystem for frontend |
| **Orchestration** | LangGraph | Supports stateful, multi-step agentic pipelines with conditional branching — needed for query rewrite → retrieve → generate → verify flows |
| **Embeddings** | Ollama (local) | Cost-free local inference, model-swappable, no API rate limits during development |
| **LLM** | LangChain abstraction (provider-agnostic) | Swap between OpenAI, Anthropic, Ollama, or any provider without code changes |
| **Vector Store** | Qdrant | Native hybrid search (dense + sparse/BM25), payload filtering, production-grade performance, self-hostable |
| **Graph DB** *(Phase 8 — planned)* | Neo4j 5.x Community | Knowledge-graph layer for multi-hop and thematic questions that flat chunk retrieval answers poorly. Chosen for Cypher (declarative variable-length traversal), the Graph Data Science library (Leiden community detection for global GraphRAG summaries), a mature async Python driver, and first-party `neo4j-graphrag` + LangChain integrations. Self-hostable via Docker; AuraDB is the managed path |
| **Relational DB** | PostgreSQL + SQLAlchemy (async) | Durable state for notebooks, sources, ingestion jobs, chat history. Async driver (asyncpg) matches FastAPI's async model. Alembic for migrations |
| **Object Storage** | MinIO (dev) / S3 (prod) | Stores original uploaded files keyed by `source_id`. Decouples upload acceptance from processing — originals survive worker crashes and enable retry. Local filesystem fallback for minimal dev setup |
| **Job Queue** | ARQ (async Redis queue) | Lightweight Python-native async task queue. Ingestion jobs run in a background worker process, not on the API thread. Built-in retry with configurable backoff, job timeout, and dead-letter tracking. Chosen over Celery for simplicity — no broker config beyond Redis, which is already needed for caching |
| **Reranker** | Cohere Rerank (cloud) or bge-reranker (local) | Cross-encoder reranking is the single highest-impact retrieval quality improvement; dual option balances cost vs. latency |
| **API Framework** | FastAPI | Async-native, auto-generated OpenAPI docs, dependency injection, SSE support |
| **Authentication** | Firebase Authentication (social sign-in) | Social login is commodity infrastructure with a long tail of correctness details — provider quirks, account linking, token rotation, revocation. Rebuilding it demonstrates willingness to rebuild commodity infrastructure, which is not the skill this portfolio is arguing for. Firebase's client SDKs own the popup and redirect flows, and the server side is a signature check against a cached public key set, so the backend stores no password, implements no OAuth callback, and has no login endpoint. Free tier covers this project's entire scope. Verification sits behind an interface, so the provider is one file |
| **Authorization** | `users.role` in PostgreSQL (`user` \| `admin`) | Roles deliberately live in our database rather than in Firebase custom claims: a claim is baked into a token that lives up to an hour, so a demotion would not take effect until refresh. The DB lookup that avoids costs ~1ms and returns `is_active` in the same row, which is an immediate revocation switch Firebase cannot offer without a round trip per request |
| **Frontend** | React + Vite + Tailwind + Redux Toolkit | Fast dev cycle, familiar stack, component-driven UI for notebook/chat/source panels |
| **Streaming** | SSE (Server-Sent Events) | Simpler than WebSockets for unidirectional LLM token streaming; native browser support |
| **TTS (stretch)** | Existing FastAPI TTS pipeline | Reuse existing infrastructure; no new dependency |

---

## 6. Cost Analysis

### 6.1 Development Costs (Self-Hosted / Local Dev)

| Resource | Cost | Notes |
|---|---|---|
| Ollama (embeddings) | **$0** | Local inference, runs on dev machine GPU |
| Qdrant | **$0** | Self-hosted via Docker |
| PostgreSQL | **$0** | Self-hosted via Docker (official image) |
| Redis (job queue) | **$0** | Self-hosted via Docker; also used for caching |
| MinIO (object storage) | **$0** | Self-hosted via Docker; S3-compatible API, drop-in replacement for prod S3 |
| Neo4j Community *(Phase 8)* | **$0** | Self-hosted via Docker. GDS Community edition covers Leiden community detection at this scale |
| Graph extraction LLM calls *(Phase 8)* | **~$2–10/month** | One extraction pass per chunk at ingestion time. Falls back to a local Ollama model for $0, at lower extraction precision |
| LLM API (OpenAI/Anthropic) | **~$5–20/month** | Development & eval usage; can fall back to Ollama for $0 |
| Cohere Rerank API | **~$1–5/month** | 1,000 free searches/month on trial; or use local bge-reranker for $0 |
| Domain + hosting (demo) | **~$5–15/month** | Optional — for live portfolio demo (e.g., Railway, Fly.io, or a small VPS) |
| **Total (dev phase)** | **$5–40/month** (**$7–50** once Phase 8 lands) | Mostly LLM API costs; all infrastructure is self-hostable via Docker Compose |

### 6.2 Production-Scale Cost Estimate (Hypothetical)

If this were deployed for real users, approximate monthly costs at ~100 active users:

| Resource | Estimated Cost | Notes |
|---|---|---|
| LLM API (generation + rewrite) | $50–200/month | Depends on query volume and model choice |
| Embedding model (hosted) | $10–30/month | If moving off local Ollama |
| Qdrant Cloud | $25–100/month | Depending on collection size and throughput |
| Cohere Rerank | $10–50/month | Based on search volume |
| PostgreSQL (managed) | $15–30/month | Small managed instance (e.g., Supabase, Neon, or RDS db.t3.micro) |
| S3 / Object Storage | $1–5/month | Original file storage; cost is negligible at portfolio scale |
| Redis (managed) | $10–25/month | Upstash or ElastiCache for job queue + caching |
| Compute (API + worker) | $30–80/month | API server + separate worker process; 2-4 vCPU, 4-8GB RAM total |
| Neo4j *(Phase 8)* | $0–70/month | Self-hosted on the existing worker VM ($0 marginal) or AuraDB Professional (~$65/month for a 1GB instance) |
| Graph extraction LLM *(Phase 8)* | $20–60/month | One-time cost per ingested document, not per query — scales with ingestion volume |
| **Total (production)** | **$141–520/month** (**$161–650** with Phase 8) | Scales with query volume, not user count |

### 6.3 Cost Optimization Strategies

Every number in §6.1 and §6.2 above is an estimate. The system measures the real one: each call to a text-generating model is written to an `llm_calls` ledger with its token counts, model, operation, and computed cost (`architecture.md` §8.3), and `GET /notebooks/{id}/usage` aggregates it. Each optimization below is therefore a hypothesis with a query that confirms or refutes it — which of the five actually pays is a question about this project's data, not about received wisdom.

- **Caching:** Cache embedding results and frequent query rewrites to reduce redundant LLM calls.
- **Local-first fallback:** Use Ollama for embeddings and bge-reranker locally to eliminate two API cost lines entirely.
- **Tiered reranking:** Only invoke the cross-encoder reranker when the initial retrieval confidence is below a threshold.
- **Batch ingestion:** Batch embedding calls during document ingestion to reduce per-request overhead.
- **Opt-in graph build (Phase 8):** Entity extraction is the most expensive ingestion step. Make it a per-notebook toggle so graph cost is only paid on notebooks that benefit from multi-hop querying.

---

## 7. Retrieval Pipeline Design

### 7.1 Ingestion Flow

Ingestion is split into a synchronous acceptance path (fast, user-facing) and an asynchronous processing path (heavy, background).

```
═══ SYNCHRONOUS (API thread) ═══════════════════════════════

  Document Upload (REST multipart / URL)
        │
        ▼
  Validate (file type, size ≤ 50MB, notebook exists)
        │
        ▼
  Compute content_hash (SHA-256)
        │
        ▼
  Deduplicate ── hash exists in sources table? ── YES → return existing source_id
        │ NO
        ▼
  Store original file → Object Storage (MinIO/S3), keyed by source_id
        │
        ▼
  Insert source record → PostgreSQL (status: "pending")
        │
        ▼
  Enqueue ingestion job → ARQ/Redis (source_id, notebook_id)
        │
        ▼
  Return 202 Accepted { source_id, status: "pending" }
        │
  (frontend polls GET /sources/{id}/status or receives SSE updates)


═══ ASYNCHRONOUS (Worker process) ═════════════════════════

  Worker picks job from queue
        │
        ▼
  Update source status → "processing" (PostgreSQL)
        │
        ▼
  Load original file from Object Storage
        │
        ▼
  Source Detection (PDF / Web / Text)
        │
        ▼
  Source-Aware Chunking
  ├── PDF:  heading-aware structural chunking, table extraction
  ├── Web:  boilerplate stripping → clean content → recursive chunking
  └── Text: recursive chunking with semantic boundaries
        │
        ▼
  Metadata Enrichment
  (source_id, source_type, section_path, page_number, url, chunk_index)
        │
        ▼
  Embedding (dense via Ollama + sparse/BM25 via Qdrant)
        │
        ▼
  Upsert to Qdrant (per-notebook collection)
        │
        ▼
  Update source status → "completed" + chunk_count (PostgreSQL)
        │
  On failure:
  ├── Increment retry_count, set status → "failed"
  ├── Store error_message in source record
  └── ARQ re-enqueues with exponential backoff (max 3 retries)
```

### 7.2 Retrieval Flow

```
User Query
      │
      ▼
  Query Rewrite (HyDE or multi-query expansion)
      │
      ▼
  Hybrid Search
  ├── Dense: cosine similarity on embeddings
  └── Sparse: BM25 keyword match
      │
      ▼
  RRF Fusion (Reciprocal Rank Fusion)
      │
      ▼
  Cross-Encoder Rerank (Cohere or bge-reranker)
      │
      ▼
  Top-k Chunks with Metadata
      │
      ▼
  LLM Generation (with citation instructions)
      │
      ▼
  Citation Verification (claim ↔ source chunk grounding check)
      │
      ▼
  Final Answer with Inline Citations
```

### 7.3 Chunking Strategy Tradeoffs

| Source Type | Strategy | Chunk Size | Overlap | Rationale |
|---|---|---|---|---|
| PDF (structured) | Heading-aware structural | 512–1024 tokens | 64 tokens | Preserve document hierarchy; section boundaries are natural semantic boundaries |
| PDF (tables) | Table-as-chunk | Entire table | None | Tables lose meaning when split; embed as a single unit with caption |
| Web pages | Boilerplate strip → recursive | 512 tokens | 64 tokens | Web content has noise (nav, footer, ads); clean first, then chunk |
| Plain text | Recursive with separators | 512 tokens | 64 tokens | `\n\n` → `\n` → `. ` → ` ` fallback hierarchy |
| (Alternative) Any | Semantic chunking | Dynamic | Boundary-based | Split on embedding similarity drops; higher quality but slower and harder to tune |

---

## 8. Evaluation Framework

### 8.1 Why Eval is First-Class

Every retrieval or chunking change must be measurable. Without evaluation, optimization is guesswork. The eval framework is not an afterthought — it's a core module that runs independently of the API layer.

### 8.2 Eval Dataset

Located at `eval/dataset/qa_pairs.jsonl`, each entry contains:

```json
{
  "question": "What is the maximum batch size for the embedding API?",
  "expected_answer": "The maximum batch size is 2048 items per request.",
  "source_chunk_ids": ["src_001_chunk_12", "src_001_chunk_13"],
  "notebook_id": "eval_notebook_001"
}
```

### 8.3 Metrics

| Metric | What It Measures | Target |
|---|---|---|
| **Precision@k** | Of the top-k retrieved chunks, how many are relevant? | ≥ 0.7 at k=5 |
| **Recall@k** | Of all relevant chunks, how many appear in top-k? | ≥ 0.8 at k=10 |
| **MRR (Mean Reciprocal Rank)** | How high does the first relevant chunk rank? | ≥ 0.75 |
| **Citation Faithfulness** | Does each cited chunk actually support the claim it's attached to? | ≥ 0.90 |
| **Answer Correctness** | Does the generated answer match the expected answer (LLM-as-judge)? | ≥ 0.80 |

### 8.4 Eval Workflow

```bash
# Run full eval suite against current pipeline config
python eval/run_eval.py --dataset eval/dataset/qa_pairs.jsonl --output eval/results/

# Compare two configs (e.g., recursive vs. semantic chunking)
python eval/compare.py --baseline eval/results/baseline.json --candidate eval/results/semantic.json
```

---

## 9. Future Direction: Knowledge Graph Layer (Neo4j)

> **Status: Planned — Phase 8.** Nothing in this section is implemented. It is documented now because it constrains decisions being made today (chunk ID stability, metadata richness, the `rag/` module boundary), and because the migration path should be a design choice rather than a retrofit.

### 9.1 The Limitation Being Addressed

Vector retrieval — even hybrid, even reranked — answers *"what does my corpus say about X?"* well and *"how do X and Y connect?"* poorly. Two question classes fail systematically:

| Question Class | Example | Why Flat Retrieval Fails |
|---|---|---|
| **Multi-hop** | "Which authors cited by this paper also worked on the optimizer used in my second source?" | The answer exists across 3 chunks in 2 documents that share no lexical or semantic overlap with the question. Top-k similarity never assembles the chain. |
| **Global / thematic** | "What are the main themes across all 15 sources, and where do they disagree?" | The answer is a property of the whole corpus, not of any k chunks. Map-reduce summarization approximates it but has no notion of which concepts actually recur. |
| **Entity-centric** | "Everything my notebook says about Qdrant." | Semantic search returns the k most similar passages, not the exhaustive set of mentions. Recall is unbounded and unknowable. |

A knowledge graph attacks all three directly: multi-hop becomes variable-length traversal, global becomes community detection over the entity graph, and entity-centric becomes a one-hop neighborhood query with complete recall.

### 9.2 Why Neo4j

| Requirement | What Neo4j Provides |
|---|---|
| Multi-hop traversal without join explosion | Native index-free adjacency; `MATCH (a)-[:RELATED_TO*1..3]-(b)` is a first-class query, not a recursive CTE |
| Global GraphRAG summaries | Graph Data Science library ships Leiden and Louvain community detection — the algorithmic core of Microsoft's GraphRAG global search |
| Grounding must survive | Relationship properties store `evidence_chunk_ids`, so every graph-derived fact still points back to a verbatim chunk and stays compatible with the existing citation verifier |
| Python-native, async | Official `neo4j` async driver; `neo4j-graphrag` and LangChain's `Neo4jGraph` / `LLMGraphTransformer` remove most boilerplate |
| Self-hostable, portable to managed | Community edition in Docker Compose for dev; AuraDB for production with no query changes |
| Inspectable | Neo4j Browser makes the extracted graph directly viewable — invaluable for debugging extraction quality and for demoing the system |

**Alternatives considered:** ArangoDB (multi-model, but weaker graph-algorithm story), Memgraph (faster, smaller ecosystem, less documentation to lean on), and a `pgrouting`/recursive-CTE approach on the existing PostgreSQL (zero new infrastructure, but multi-hop queries become unreadable and community detection would have to be hand-rolled in Python).

### 9.3 Proposed Graph Model

```
(:Notebook {id})
     │ :HAS_SOURCE
     ▼
(:Source {id, filename, source_type, url})
     │ :HAS_CHUNK
     ▼
(:Chunk {id, chunk_index, text, section_path, page_number})
     │ :NEXT (chunk_index + 1, same source)
     │
     │ :MENTIONS {count, confidence}
     ▼
(:Entity:Concept|Person|Organization|Technology|Location|Event
        {id, name, normalized_name, description, aliases[]})
     │ :RELATED_TO {type, description, confidence, evidence_chunk_ids[]}
     ▼
(:Entity ...)
     │ :IN_COMMUNITY
     ▼
(:Community {id, level, title, summary, entity_count})
```

Two invariants make this safe:

1. **The graph never becomes a second source of truth.** `Chunk` nodes mirror Qdrant points by ID; entities and relations are derived data. Dropping the whole graph degrades the system to today's behavior and loses nothing durable.
2. **Every derived edge carries evidence.** `RELATED_TO.evidence_chunk_ids` links back to the chunks the LLM extracted it from, so a graph-sourced claim goes through the same citation verification as a vector-sourced one.

### 9.4 Retrieval Modes

| Mode | Trigger | Mechanism |
|---|---|---|
| **Vector-only** (today) | Default; factual lookup questions | Existing hybrid search → RRF → rerank |
| **Local graph** | Question names specific entities | Resolve entities → 1–2 hop neighborhood → collect evidence chunks → merge with vector candidates via RRF → rerank |
| **Global graph** | Question is thematic ("main themes", "how do sources disagree") | Map over community summaries at the chosen hierarchy level → reduce into an answer |
| **Hybrid** (target default) | Everything else | Vector retrieval first, then graph expansion from entities found in the top-k chunks — catches the neighbor chunk that similarity missed |

Graph retrieval is **additive**: it contributes candidates into the existing fusion + rerank + verify pipeline rather than replacing it. If Neo4j is unreachable, retrieval falls back to vector-only and logs a warning — the graph is never on the critical path for a basic answer.

### 9.5 Ingestion Impact

Graph construction runs as a **second, independent ARQ job** enqueued after a source reaches `completed`, not as an extra step inside the existing ingestion pipeline. This keeps three properties: a source becomes searchable at today's latency, extraction failures never mark a successfully-vectorized source as failed, and the graph can be rebuilt for existing notebooks without re-uploading anything.

```
[existing]  upload → store → chunk → embed → Qdrant → source: completed
                                                            │
[Phase 8]                                                   ▼
            enqueue graph job → extract entities/relations per chunk
                              → resolve & merge duplicates
                              → MERGE into Neo4j (idempotent by entity id)
                              → recompute communities (Leiden, GDS)
                              → summarize communities via LLM
                              → source.graph_status: completed
```

### 9.6 Evaluation Plan

The graph layer is only justified if it measurably improves answers, so Phase 8 ships with its own eval slice rather than a claim:

- **New dataset:** `eval/dataset/multihop_qa.jsonl` — questions whose ground-truth answer requires evidence from ≥2 documents.
- **A/B comparison:** vector-only vs. hybrid graph-augmented retrieval on both the existing and multi-hop datasets, using the same precision/recall@k, MRR, and citation-faithfulness metrics.
- **Cost accounting:** extraction cost per document and added query latency reported alongside quality deltas.
- **Kill criterion:** if graph augmentation does not improve multi-hop recall@10 by ≥0.15 while holding single-hop precision@5 within 0.03 of baseline, the layer stays off by default and is documented as a negative result — which is itself a defensible portfolio artifact.

### 9.7 Compatibility Requirements on Today's Code

To keep Phase 8 additive rather than a rewrite, the current build must hold three lines:

1. **Chunk IDs are stable and deterministic** (UUID5 over `source_id + chunk_index`) — already the case, and it becomes the join key between Qdrant and Neo4j.
2. **`src/rag/` stays free of infrastructure concerns** — the graph store is injected into the retrieval pipeline the same way the vector store is, behind a protocol.
3. **Retrieval config is a data object, not branching logic** — adding `retrieval_mode: vector | local | global | hybrid` to `RetrievalConfig` should not require touching route handlers.

---

## 10. Non-Functional Requirements

| Requirement | Target | Rationale |
|---|---|---|
| **Latency (retrieval + generation)** | First token < 2s, full answer < 10s | Acceptable UX for a chat-style interface |
| **Streaming** | SSE token-by-token delivery | Users see the answer forming in real time |
| **Document size limit** | 50MB per file, 20 sources per notebook | Practical limits for a portfolio demo; validated on upload before storage |
| **Upload responsiveness** | Upload accepted < 1s (202 response) | File is stored and job enqueued; processing happens asynchronously |
| **Ingestion observability** | Source status visible in real time | Frontend polls or subscribes to SSE for pending → processing → completed/failed transitions |
| **Retry on failure** | Max 3 retries with exponential backoff | Worker crashes, Ollama timeouts, and transient errors don't permanently lose uploads |
| **Concurrency** | 5 simultaneous users | Portfolio scope; worker pool and API are independently scalable |
| **Data isolation** | Per-notebook Qdrant collections + row-level DB isolation | No cross-notebook data leakage in vector store or relational state |
| **Tenant isolation** | No cross-user access to documents, conversations, or spend | Enforced at one boundary — `notebooks.user_id` — because every other store is already keyed by `notebook_id` and inherits from it |
| **Auth overhead** | < 5ms added p95 per request | Token signature verified against in-process cached public keys (no network call) plus one indexed unique lookup for role and active status |
| **Revocation** | Immediate for local disable; ≤ 1h for provider-side disable | `users.is_active` is read on every request; the admin path sets both so the local switch is the one that binds |
| **Enumeration resistance** | An unowned resource is indistinguishable from a nonexistent one | `404` for anything the caller cannot reach; `403` reserved for cases with nothing left to leak |
| **Admin accountability** | Every cross-user admin action is attributable | `admin_actions` rows with `ON DELETE RESTRICT` on the actor and no delete route |
| **Idempotent ingestion** | Re-upload same doc = no duplicates | SHA-256 content_hash checked against PostgreSQL before storage |
| **Original file durability** | Originals persisted in object storage indefinitely | Enables re-ingestion with new chunking strategies without re-upload |
| **Error handling** | Graceful degradation on LLM/embedding failures | Retry with backoff; error_message stored per source; clear status in UI |

---

## 11. Project Milestones & Timeline

| Phase | Scope | Duration | Status |
|---|---|---|---|
| **Phase 1: Core Ingestion + Infrastructure** | Docker Compose (PostgreSQL, Redis, MinIO, Qdrant), DB models + Alembic migrations, object storage service, ARQ worker scaffold, document loaders (PDF, web, text), source-aware chunkers, metadata enrichment, Qdrant upsert | 2–3 weeks | 🔧 In Progress |
| **Phase 2: Retrieval Pipeline** | Query rewrite, hybrid search, RRF fusion, cross-encoder rerank | 1–2 weeks | ⬜ Planned |
| **Phase 3: Generation + Grounding** | LLM generation with citations, citation verification, SSE streaming | 1–2 weeks | ⬜ Planned |
| **Phase 4: API + Frontend** | FastAPI routes, React notebook UI, chat interface, source panel | 2–3 weeks | ⬜ Planned |
| **Phase 5: Eval Framework** | qa_pairs dataset, precision/recall/MRR/faithfulness metrics, comparison tooling | 1 week | ⬜ Planned |
| **Phase 6: Audio Overview** | Conversational script generation, TTS integration, audio player UI | 1–2 weeks | ⬜ Stretch |
| **Phase 7: Polish + Deploy** | Error handling, edge cases, demo deployment, README, portfolio writeup | 1 week | ⬜ Planned |
| **Phase 7a: Authentication + Roles** | Firebase social sign-in, `users` + `admin_actions` tables, `notebooks.user_id` + `llm_calls.user_id`, the three auth dependencies, `/me` and `/admin/*` routes, tenant-isolation tests | 1 week | ⬜ Planned |
| **Phase 8: Knowledge Graph (Neo4j)** | Neo4j in Docker Compose, graph schema + constraints, entity/relationship extraction job, entity resolution, Neo4j `MERGE` upsert, local + global graph retrieval, community detection & summaries, graph explorer UI, multi-hop eval dataset and A/B results | 3–4 weeks | ⬜ Future |

**Estimated total: 10–15 weeks** for Phases 1–7a (part-time, alongside other work), plus 3–4 weeks for Phase 8.

Phase 7a lands after deployment rather than before it, because until the system is exposed to more than one person, ownership is a column nobody reads. Steps 1–4 of the rollout (`architecture.md` §5.6) are invisible to users and independently revertable, and nothing before the final step requires a Firebase project to exist — so the work can start early without blocking on an account. Its one-week estimate is a claim the architecture is making about itself: multi-tenancy is normally the change that puts a filter in every query, and here it should be one foreign key and three dependencies. If it takes three weeks, the notebook boundary was not doing what §5.6 says it does.

Phase 8 is deliberately gated behind Phase 5: without a working eval framework there is no way to prove the graph layer earns its cost, and an unmeasured GraphRAG implementation is exactly the kind of unfalsifiable claim this project is built to avoid.

---

## 12. Risks & Mitigations

| Risk | Impact | Likelihood | Mitigation |
|---|---|---|---|
| LLM API costs exceed budget during heavy eval runs | Medium | Medium | Use Ollama as default for dev/eval; reserve cloud LLMs for final benchmarks |
| PDF parsing fails on complex layouts (multi-column, scanned) | High | High | Use PyMuPDF + fallback to OCR (Tesseract); flag unparseable pages in metadata |
| Reranker latency slows retrieval unacceptably | Medium | Low | Batch rerank calls; set a latency budget and skip reranking if exceeded |
| Citation verification is too strict (drops valid claims) | High | Medium | Tune verification threshold on eval set; use semantic similarity, not exact match |
| Qdrant hybrid search BM25 quality is poor on short chunks | Medium | Medium | Experiment with chunk size and BM25 parameters; compare against standalone BM25 index |
| Scope creep into features that don't demonstrate RAG depth | Low | High | Strict phase gating; audio overview is explicitly a stretch goal |
| Firebase outage blocks all sign-in | Medium | Low | Already-issued tokens keep working until they expire, so active sessions survive a short outage. Verification is local, so an outage does not affect requests in flight. The verifier is an interface, so replacing the provider is one implementation file rather than a rewrite |
| Admin role becomes a silent backdoor to every user's documents | High | Low | Reach is deliberate and documented (`architecture.md` D19) rather than fenced off with a boundary support work would break. It is paid for by a mandatory audit trail that cannot be deleted through the API, self-modification and last-admin lockouts, and a `bootstrap_admin_emails` list small enough to review in a config diff |
| An unauthenticated route ships by accident | High | Medium | The failure is silent — an open endpoint does not raise, log, or fail a test, it just works for everyone. A test enumerates the app's routes and asserts every one except `/health` and `/live` declares an auth dependency (`software-architecture.md` §10, constraint 7) |
| *(Phase 8)* Entity extraction cost/latency dominates ingestion | Medium | High | Extraction is a separate opt-in job, not inline; batch chunks per LLM call; local Ollama model as the default extractor with a cloud model reserved for benchmark runs |
| *(Phase 8)* Entity resolution produces near-duplicate nodes ("Qdrant" vs "Qdrant DB") | Medium | High | Normalize + embed entity names, merge above a similarity threshold, keep an `aliases[]` array; tune the threshold on the eval set rather than by eye |
| *(Phase 8)* Graph adds complexity without measurable answer quality gain | High | Medium | Explicit kill criterion in §9.6 — if the A/B shows no multi-hop gain, ship it off-by-default and document the negative result |
| *(Phase 8)* Two stores drift out of sync (chunks in Qdrant, none in Neo4j) | Medium | Medium | Shared deterministic chunk IDs; graph writes are idempotent `MERGE`s; a reconciliation script compares point IDs against `:Chunk` node IDs per notebook |

---

## 13. Success Criteria

This project succeeds if:

1. **Technical depth is demonstrable.** A technical interviewer can ask about any design decision (why hybrid search over pure dense? why source-aware chunking? why citation verification?) and receive a data-backed answer with eval results.

2. **Retrieval quality is measurable.** The eval framework produces concrete numbers, and I can show the impact of specific changes (e.g., "adding reranking improved precision@5 from 0.62 to 0.78").

3. **Architecture is clean.** The `rag/` engine runs from CLI, eval scripts, or the API — no coupling to the web framework.

4. **The system actually works end-to-end.** A user can upload documents, ask questions, and get grounded answers with citations — not just isolated components.

5. **The codebase is portfolio-ready.** Clean code, clear module boundaries, README with architecture diagrams, and a live demo (optional).

6. **The architecture absorbs a major extension without a rewrite.** Phase 8 (the Neo4j knowledge-graph layer) plugs into the existing retrieval pipeline as an additional candidate source behind a protocol — if that turns out to require restructuring `rag/`, the module boundaries were wrong.

---

## 14. References & Inspiration

- Google NotebookLM — product inspiration for the notebook + grounded Q&A UX
- LangGraph documentation — orchestration framework for multi-step retrieval pipelines
- Qdrant hybrid search — native dense + sparse search with RRF fusion
- RAGAS framework — evaluation metrics for RAG systems (precision, recall, faithfulness)
- "Precise Zero-Shot Dense Retrieval without Relevance Labels" (HyDE paper) — hypothetical document embeddings for query rewriting
- "From Local to Global: A Graph RAG Approach to Query-Focused Summarization" (Microsoft GraphRAG) — entity graph construction, Leiden communities, and the local/global retrieval split adopted in §9.4
- Neo4j GraphRAG documentation and the `neo4j-graphrag` Python package — retrievers, schema modeling, and vector-index-plus-traversal patterns
- Neo4j Graph Data Science library — Leiden/Louvain community detection used for global graph summaries

---

*This document is a living artifact. It will be updated as the project evolves and design decisions are validated through evaluation.*