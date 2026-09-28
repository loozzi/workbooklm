# WorkbookLM — Architecture Detail Document

> **Version:** 1.25
> **Author:** Nguyen Quang Thao
> **Date:** September 2026
> **Parent Document:** WorkbookLM Project Proposal v1.1
> **Status:** Living Document

> **Changelog v1.25** — Follow-up questions leave the answer's thread (D45 amended). `AnswerJob` no longer runs `suggest_followups`, so `done` never waits on it (it could wait up to 15 s), and the `suggestions` SSE event is gone. The client asks with `POST /chat/answers/{id}/suggestions` once the answer is final: the first call generates from the saved question, answer and the passages in `retrieved_chunks_json` (read back from Qdrant, scoped to the notebook), stores them in `chat_answers.suggested_questions` and bills them to the answer; later calls read them back. A failure or a 15 s timeout returns `[]` and stores nothing, so the next call tries again. `AnswerRun.passages` is removed.

> **Changelog v1.24** — The agent is built with LangChain's `create_agent`, not Deep Agents' `create_deep_agent` (D47 amended, §5.7). `create_deep_agent` always added eight tools — `ls`, `read_file`, `write_file`, `edit_file`, `delete`, `glob`, `grep`, `task` — whose schemas cost about 2.5k prompt tokens on every model turn (58 for `search_notebook` alone) and offered calls a notebook Q&A never needs. `deepagents` is no longer a dependency; subagents, if they return, come back as a `task` tool of our own. The agent may now answer small talk without searching: the translator lets a short (≤ 300 characters), marker-free reply through when the run never searched, and still replaces every other sourceless answer with the abstention. The agent engine now also sends `citation` events, pending then scored, like the RAG engine; `tool` is a new SSE event, stored in `chat_answers.tool_calls`.

> **Changelog v1.23** — `search_notebook` reads the run's scope from LangGraph's runtime context instead of a closure (§5.7, D47). A frozen `AgentContext` dataclass (`agents/state.py`), passed as `create_deep_agent(context_schema=AgentContext)`, carries two things: `search`, an async function the engine builds per answer with the scope, the pipeline, the retrieval config and the `retrieve` span already bound in, and the run's `CitationNumbering`. The tool becomes a module-level `@tool` that takes `runtime: ToolRuntime[AgentContext]`, an injected argument LangChain leaves out of the model's schema, so the model still sets only `query`; it no longer imports the pipeline, the tracing helpers or anything from `services/`. The `searching` status goes out through `runtime.stream_writer` and the graph's `custom` stream mode, so the event queue and the engine's `_merged` are dropped. With nothing per answer left inside the tool, the agent is compiled once per engine (`agents/agent.py` `make_agent`), and each answer passes `context=AgentContext(...)` to `agent.astream`. A subagent reads the same context, because LangGraph merges the parent run's runtime into a nested graph. No `state_schema` is added: nothing per run needs to live in graph state yet.
>
> **Changelog v1.22** — D47 is partly built, and its code lives in `src/agents/` rather than the planned `services/agent/`: `agents/citations.py` (`NumberedSource`, `CitationNumbering`, `collect_sources`), `agents/tools/search_notebook.py`, `agents/stream.py` (`StreamTranslator`) and `agents/prompts.py`, beside `services/agent_answers.py`. Built: the tool, the numbering, the stream translator with its half of the grounding invariant, `UsageCallbackHandler`, and `AgentAnswerEngine` itself. Not built: the harness constraints, the forcing middleware (`agents/middlewares/` is empty), citations and verification on agent answers, and the `chat.engine` switch in `api/app.py`. The `agent` defaults are now 3 searches and 6000 context tokens (§7.2), and `subagents_enabled` is dropped until subagents are built. The producer is `AnswerJob` (was `build_producer`). `GET /chat/sessions/{id}/messages` returns the active branch as a plain list rather than a `Page` (§6.2).
>
> **Changelog v1.21** — Designed, not built: an agent answer engine (D47, new §5.7). `AgentAnswerEngine` is built on Deep Agents' `create_deep_agent`, lives in `services/`, and is a second implementation of `AnswerEngineProtocol`. `chat.engine` chooses it (`rag` stays the default), so the gateway, persistence and routes are unchanged. Retrieval becomes one tool, `search_notebook(query)`, with the notebook scope bound in a closure and never passed as a tool argument. The tool returns its sources with its output (`response_format="content_and_artifact"`): the model reads numbered passages, and the engine collects the numbered `ScoredChunk`s from each `ToolMessage.artifact`. A per-run `CitationNumbering` keeps `[n]` unique across searches. Citation extraction moves to `rag/generation/citations.py`, which both engines share. Agent model calls reach `llm_calls` through a `UsageCallbackHandler` in `services/llm/`, as the new operations `agent_step` / `agent_subagent` (§4.1, §8.3). `status` gains a `searching` stage with its query and a reserved `delegating` stage (§6.2). The new `agent` settings group holds the agent's budgets (§7.2). Prompt injection through source text gets its own §8.5 row. `langgraph`/`deepagents` may be imported only under `services/agent*` (§3.1).

> **Changelog v1.20** — Citation verification embeds claims only (D46): `VectorStore.search` returns each point's stored dense vector (`with_vectors=["dense"]`) on `ScoredChunk.dense_vector` (excluded from dumps), and `CitationVerifier` seeds its session and `averify` with those vectors instead of re-embedding the cited chunks. The producer writes citation scores before it waits for the follow-up suggestions, and the web shows "Checking citations…" only while a score is outstanding.
>
> **Changelog v1.19** — Suggested questions (D45). Follow-ups: a `suggest_followups` call per answer, run beside citation verification, sent as a new `suggestions` SSE event before `done` (§6.2) and stored in `chat_answers.suggested_questions`, which the transcript returns. Starters: the worker's new `refresh_starter_questions` job — enqueued after each ingest (deferred by `suggestions.starter_debounce_seconds`) and after a source delete — samples the first chunks of each processed source (`VectorStore.sample_chunks`, scoped like every read) and stores `notebooks.starter_questions` with `starter_fingerprint`; `GET /notebooks/{id}/starter-questions` serves them (§6.1). New ledger operations `suggest_followups` / `suggest_starters` (§8.3) and a `suggestions` settings group.
>
> **Changelog v1.18** — Brought back in line with the code. §3 is the real tree: `common/`, `repo/`, `services/llm/`, `services/sources.py`, `services/rag_answers.py`, `vector_store.py` (hybrid search and RRF live there — there is no `hybrid_search.py`), `sparse_encoder.py`, `cloudflare_embeddings.py`, `titler.py`, `loaders/markdown.py`, `routes/{me,chunks,usage}.py`, `eval/{corpus,latency,schemas}.py`, the `scripts/` that exist, and `web/` (Next.js). `storage.py` is one boto3 class, not a protocol. §4.1 describes the conversation tree of D40 — `chat_answers`, `chat_messages.parent_answer_id`/`depth`, `chat_sessions.active_answer_id`, citations and `llm_calls` keyed by `answer_id` — instead of the flat `position`/`role` table. §5.2: `RetrievalPipeline` is plain async code, not a LangGraph `StateGraph` (D5 amended). §6.1: routes are served at the root, not under `/api/v1`; `PATCH /notebooks/{id}` is listed; summary and deep-search are marked unimplemented. §6.2: the `answered`/`done` events carry `answer_id`. Decision log: D40 added, D35/D36 put in order, D43 (the web proxy) and D44 (the identity switch lives in the web client) recorded.

> **Changelog v1.17** — The `/admin/*` routes exist (§6.1–6.2): `GET /admin/users`, `PATCH /admin/users/{id}`, `GET /admin/notebooks`, `GET /admin/usage`, `GET /admin/audit`, in `api/routes/admin.py` over `repo/admin.py`. `PATCH` goes through `api.auth.change_user`, which refuses self-modification and the last active admin's removal and writes one `admin_actions` row per changed field. `/admin/usage` nests its totals under `totals` like the other usage reports, and its groups carry `label` rather than `email`. `LlmUsageReader` gains `by_user` and `by_model`. The web UI adds an `/admin` area and a User ⇄ Admin switch between two `dev:` tokens (real sign-in is still to come). `cost_tracking_enabled` remains unimplemented.

> **Changelog v1.16** — Embedding calls are in the `llm_calls` ledger (§4.1, §8.3, D42). Three new operations — `embed_query` (retrieval), `embed_verify` (the citation verifier) and `embed_documents` (ingest) — are recorded by `MeteredEmbeddingService` in `services/llm/embeddings.py`, a wrapper built per answer or per ingest attempt around the shared `EmbeddingService`, with input tokens counted locally. The ingestion worker now writes the ledger too: one row per attempt's embedding, under the attempt's `job_id` and the notebook owner's `user_id`, retried and failed attempts included. `IngestionService.ingest` takes an optional per-call `embedding_service`. The default embedding models are priced at a provisional $0. Reranking remains untracked.

> **Changelog v1.15** — `POST /notebooks/{id}/chat` accepts an optional `source_ids` subset, passed through `build_producer` to `RetrievalPipeline.aretrieve` (§6.2, D29); an empty list is `422`. The web UI ticks sources in the sources panel and sends the selection with each question.

> **Changelog v1.14** — Usage is readable: `GET /notebooks/{id}/usage` (totals, `by_operation`, `by_session`) and the new `GET /me/usage` (totals, `by_notebook`, `by_operation`), both read by `LlmUsageReader` in `repo/llm_calls.py` (§6.1–6.2). The report nests its totals under `totals` and adds token sums. `llm_calls` gains `session_id` (§4.1), written by the chat path on success and failure alike and backfilled from `message_id`. Spend in a deleted notebook or chat is reported under a `null` key rather than dropped. `/admin/usage` and `cost_tracking_enabled` remain unimplemented.

> **Changelog v1.13** — `chat_sessions.updated_at` is documented (§4.1) and now means "last active": appending a message bumps it, so the session list, ordered by it, puts the chat just used on top. Migration `85a525fc86dd` backfills existing sessions from their newest message.

> **Changelog v1.12** — A question whose run failed keeps its row but no longer reaches the model: the history handed to `RetrievalPipeline` and generation is answered turns only, so a failed question — or one whose answer was stopped before its first token — is left out with it (§6.2). A session is now titled by its first *answered* question rather than the one at `position == 1`, so a session whose first run failed is still named (D37).

> **Changelog v1.11** — Added `GET /notebooks/{id}/chunks?ids=…` (§6.1–6.2): the passages behind a citation's chunk ids, read with `VectorStore.get_chunks` — a `scroll` whose filter carries the notebook scope and the IDs together, so the D29 rule covers reads by id as well as searches (§4.2).

> **Changelog v1.10** — The `llm_calls` ledger exists (§4.1): model `LlmCall`, migration `add_llm_calls`, and `LlmCallRepository.add_many`. The chat path persists every LLM call of an answer — including the session `title` call — linked to `notebook_id`, `user_id` and `message_id`, in its own transaction after the answer commits; a failed run still writes the calls it made (§8.3). `GET /notebooks/{id}/usage` and the `cost_tracking_enabled` setting remain unimplemented.

> **Changelog v1.9** — `POST /notebooks/{id}/add-url` is implemented as specified (§6.2, D22–D24): `SourceIntakeService.accept_url` validates, normalizes and dedupes the URL and writes a `pending` web row for the worker to fetch. Validation now also refuses credentials in the URL and applies the 500-character cap after normalization; the trailing-slash and query-sort rules are spelled out for a bare `/` and repeated keys. `GET /sources/{id}/download` returns `409 SOURCE_UNAVAILABLE` for a web source not fetched yet.

> **Changelog v1.8** — Chat sessions are titled automatically: the first question's thread carries a new `title` SSE event before `done`, produced by one `title` LLM call run alongside the answer and persisted to `chat_sessions.title` (§6.2, D37). New `title` ledger operation (§4.1, §8.3). `POST /notebooks/{id}/chat` now rejects a `session_id` belonging to another notebook with `404 CHAT_SESSION_NOT_FOUND` (§6.2).

> **Changelog v1.7** — Every chunk carries `char_start`/`char_end` into `LoadedDocument.canonical()`, recorded while it is cut, from both chunkers (§5.1; `evaluation.md` §3.1). `_select_chunker` now returns `StructuralChunker` for pdf and web (§5.1); `VectorStore.delete_source` trims a re-ingested source's leftover points after the upsert (§4.2, D32). A pdf/web chunk that no heading governs has `section_path == [document.title]` rather than `[]`, and `validate_chunk` rejects an empty path for those two types (D31); `PdfLoader` falls back to the filename for its title. Tables are chunked inside `StructuralChunker` rather than by a composed `TableChunker` (§5.1, D30): a TABLE block is always its own chunk, captioned by its `section_path`, and an oversized one is cut by row with the header repeated on every piece (`chunkers/table.py::split_table`). `StructuralChunker` now serves both pdf and web.

> **Changelog v1.6** — Every Qdrant search is now scoped by a filter inside the engine as well as by its collection: points carry `notebook_id` in the payload, `notebook_id` and `source_id` get UUID payload indexes, and each leg — including each RRF prefetch — filters on `notebook_id` plus an optional `source_ids` subset (§4.2, §5.2, D29). `RetrievalPipeline.aretrieve` and `RetrievalResult` gain `source_ids`. The post-rerank "Metadata Filter" stage is removed from the pipeline diagram: filtering results after retrieval breaks top-k silently. Points ingested before v1.6 carry no `notebook_id` and must be re-ingested.

> **Changelog v1.5** — Added query condensing: `RetrievalPipeline.aretrieve` takes chat history as `list[ChatTurn]`, and a new `QueryCondenserProtocol` stage turns a follow-up into a standalone question before rewrite, search and rerank, reading history trimmed to `condense_history_max_tokens` (§5.2, §9.2, D28). New `condense_query` ledger operation (§4.1, §8.3) and `condense_ms` stage timing. `notebook_id` is now stamped on every `LLMUsage` by the client that made the call (§8.3).

> **Changelog v1.4** — Moved the LLM wrapper (`LLMClient`, `LLMUsage`, `UsageSink`, pricing) from `rag/llm/` to `services/llm/` so every caller, the engine included, shares one client; `rag/` imports it directly as the single named exception to the dependency rule (§3.1, §5.3, §8.3, D27).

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
├── Makefile                        # up · migrate · api · worker · web · test · lint · eval · compare
├── ruff.toml
├── docker/
│   ├── docker-compose-dev.yaml     # PostgreSQL, Redis, Qdrant, MinIO, Phoenix, worker (+ Neo4j in Phase 8)
│   └── worker.Dockerfile
│
├── src/                            # the Python project: pyproject.toml, uv venv, .env
│   ├── config.py                   # Pydantic Settings — single source of truth, the only env reader
│   ├── main.py                     # uvicorn entry point
│   ├── alembic.ini
│   ├── alembic/                    # env.py takes the DSN from Settings; versions/ excluded from ruff
│   │
│   ├── common/                     # process-wide plumbing, imported by every entry point
│   │   ├── logging.py              # structlog configuration
│   │   ├── tracing.py              # Phoenix/OpenInference setup, operation_span, trace_session (D36, D39)
│   │   └── pagination.py           # Page[T] + page/page_size params
│   │
│   ├── models/                     # SQLAlchemy ORM models — never imported by rag/
│   │   ├── __init__.py             # imports every model so Alembic sees Base.metadata whole
│   │   ├── base.py                 # DeclarativeBase, naming convention, TimestampMixin
│   │   ├── user.py                 # User, UserRole ('user' | 'admin')
│   │   ├── admin_action.py         # AdminAction — the cross-user audit trail
│   │   ├── notebook.py             # Notebook (owned: user_id FK)
│   │   ├── source.py               # Source, SourceType, SourceStatus, EXTENSION_TO_SOURCE_TYPE
│   │   ├── ingestion_job.py        # IngestionJob — one row per attempt (D26)
│   │   ├── chat.py                 # ChatSession, ChatMessage, ChatAnswer, ChatCitation, ChatCitationChunk (D40)
│   │   └── llm_call.py             # LlmCall — the cost ledger (§8.3)
│   │
│   ├── repo/                       # queries over models/: flush, never commit; scope arrives from api.auth
│   │   ├── notebooks.py · sources.py · ingestion_job.py
│   │   ├── chat.py                 # sessions, the question tree, answers, citations, branch_to/load_history
│   │   ├── llm_calls.py            # ledger writes + LlmUsageReader (notebook, account, admin reports)
│   │   └── admin.py                # cross-account reads behind /admin/*
│   │
│   ├── services/                   # infra wrappers and the application services built on them
│   │   ├── database.py             # async engine + sessionmaker, connect/close/ping
│   │   ├── storage.py              # one boto3 class for MinIO and S3 — no protocol (an endpoint differs, not behavior)
│   │   ├── queue.py                # ARQ enqueue
│   │   ├── identity.py             # IdentityVerifier protocol + Firebase/dev verifiers
│   │   ├── sources.py              # SourceIntakeService: validate, hash/normalize, store, insert, enqueue
│   │   ├── chat_stream.py          # Redis Stream per thread: publish, replay, TTL
│   │   ├── chat_runner.py          # owns in-flight answer tasks; drain/cancel on shutdown
│   │   ├── chat_answers.py         # AnswerEngineProtocol + the event sequence and persistence around a run
│   │   ├── rag_answers.py          # RagAnswerEngine: retrieval → generation → verification behind the gateway
│   │   ├── agent_answers.py        # AgentAnswerEngine (D47, partly built): create_agent, retrieval as a tool
│   │   ├── answer_timings.py       # per-stage timings of one answer, logged once
│   │   └── llm/                    # the one door to a model — a leaf rag/ may import (D27)
│   │       ├── client.py           # LLMClient: ainvoke/astream, timed, priced, recorded
│   │       ├── callbacks.py        # ◇ planned (D47) — UsageCallbackHandler: the ledger for calls a harness makes
│   │       ├── embeddings.py       # MeteredEmbeddingService (D42)
│   │       ├── factory.py          # Settings → chat model; provider quirks live here
│   │       ├── pricing.py          # USD per 1M tokens + PRICING_VERSION (D15)
│   │       ├── schemas.py          # LLMUsage
│   │       └── usage.py            # UsageSink protocol + ListUsageSink
│   │
│   ├── rag/                        # ◆ Core engine — ZERO web-framework imports
│   │   ├── schemas.py              # Pydantic I/O boundary + RAGError hierarchy
│   │   │
│   │   ├── ingestion/
│   │   │   ├── service.py          # IngestionService: load → chunk → embed → upsert
│   │   │   ├── loaders/
│   │   │   │   ├── base.py         # LoaderProtocol
│   │   │   │   ├── pdf_loader.py   # pymupdf4llm → Markdown → blocks
│   │   │   │   ├── web_loader.py   # fetch() (manual/crawl4ai/jina, D25) + load() of the archive
│   │   │   │   ├── text_loader.py  # plain text and Markdown, encoding detection
│   │   │   │   └── markdown.py     # Markdown → ContentBlocks, shared by the three loaders
│   │   │   └── chunkers/
│   │   │       ├── base.py         # ChunkerProtocol, validate_chunk
│   │   │       ├── structural.py   # heading-aware, tables atomic (pdf + web)
│   │   │       ├── recursive.py    # recursive token splitter (text, and the baseline)
│   │   │       ├── table.py        # split_table: row-wise, header repeated (helper, D30)
│   │   │       └── semantic.py     # (empty) embedding-similarity boundaries — planned
│   │   │
│   │   ├── retrieval/
│   │   │   ├── pipeline.py         # RetrievalPipeline: condense → rewrite → search → fuse → rerank → truncate
│   │   │   ├── query_condenser.py  # QueryCondenserProtocol + LLM condenser (D28)
│   │   │   ├── query_rewriter.py   # QueryRewriterProtocol: HyDE, multi-query
│   │   │   ├── vector_store.py     # Qdrant: per-embedding collections, hybrid dense+sparse + RRF, _scope_filter (D29, D38)
│   │   │   ├── sparse_encoder.py   # local BM25 vectors for the sparse leg
│   │   │   ├── embeddings.py       # EmbeddingService + embedding fingerprint
│   │   │   ├── cloudflare_embeddings.py  # Workers AI over httpx (D38)
│   │   │   └── reranker.py         # RerankerProtocol only — no implementation yet
│   │   │
│   │   ├── generation/
│   │   │   ├── service.py          # GenerationService: one streamed call, [n] markers → citations
│   │   │   ├── citations.py        # ◇ planned (D47) — [n] → Citation rules, shared by both engines
│   │   │   ├── verifier.py         # CitationVerifier: claim ↔ chunk embedding similarity (D6)
│   │   │   ├── titler.py           # session title from the first answered question (D37)
│   │   │   ├── summarizer.py       # (empty) map-reduce notebook summary — planned
│   │   │   └── prompts/            # qa_system · qa_citation · condense · hyde · multi_query · title · summary (empty)
│   │   │
│   │   └── graph/                  # ◇ PHASE 8 — planned, not yet created
│   │       ├── schema.py · extractor.py · resolver.py · store.py
│   │       ├── community.py · retriever.py
│   │       └── prompts/            # extraction · community
│   │
│   ├── agents/                     # D47, partly built — with services/agent_answers.py, the only importers of langgraph/langchain.agents
│   │   ├── agent.py                # make_agent: the deep agent, compiled once per engine
│   │   ├── state.py                # AgentContext: the run's scoped search + numbering (context_schema)
│   │   ├── tools/search_notebook.py  # search_notebook(query) over runtime.context
│   │   ├── citations.py            # NumberedSource (the tool's artifact), CitationNumbering ([n] per run), collect_sources
│   │   ├── stream.py               # StreamTranslator: graph stream parts → wire events, artifacts collected
│   │   ├── middlewares/            # ◇ planned — forced search until a tool result carries a source
│   │   └── prompts.py              # the agent's system prompt (grounding rules)
│   │
│   ├── workers/
│   │   ├── ingestion_worker.py     # ARQ task: pick job → IngestionService → update DB, ledger rows
│   │   ├── settings.py             # WorkerSettings (concurrency, retry, timeouts), startup/shutdown
│   │   └── graph_worker.py         # ◇ PHASE 8 — build graph for a processed source
│   │
│   └── api/
│       ├── app.py                  # create_app(settings), lifespan, error handlers, routers
│       ├── auth.py                 # current_user, require_admin, owned_notebook, change_user, audit helper
│       ├── dependencies.py         # DI wiring + MANAGED_CLIENTS
│       ├── errors.py               # ApiError + every error code
│       └── routes/
│           ├── health.py           # GET /health (dependency checks), GET /live
│           ├── me.py               # GET /me
│           ├── notebooks.py        # create, list, get, rename (PATCH), delete
│           ├── sources.py          # upload, add-url, list, status, get, download, delete, reingest
│           ├── chunks.py           # GET /notebooks/{id}/chunks?ids=…
│           ├── chat.py             # sessions, messages, POST /chat, retry, edit, branch switches, thread SSE, stop
│           ├── usage.py            # GET /notebooks/{id}/usage, GET /me/usage
│           ├── admin.py            # /admin/* — users, notebooks, usage, audit log
│           ├── summary.py          # (empty) POST /summary — planned
│           └── graph.py            # ◇ PHASE 8 — graph status, subgraph query, entity lookup
│
├── eval/                           # run as `uv run --project src python -m eval.<module>`
│   ├── dataset/
│   │   ├── qa_pairs.jsonl          # ground truth anchored to character spans, not chunk ids
│   │   └── corpus/                 # the frozen documents those spans point into
│   ├── metrics/
│   │   ├── retrieval.py            # precision@k, recall@k, hit@k, MRR, nDCG@k
│   │   ├── resolve.py              # evidence spans → which retrieved chunk covers which span
│   │   └── faithfulness.py         # (empty) LLM-as-judge — planned; no judge/ yet
│   ├── corpus.py                   # corpus manifest check
│   ├── schemas.py                  # dataset entry + result file formats
│   ├── run_eval.py                 # score the dataset → one result JSON in results/
│   ├── compare.py                  # paired bootstrap CIs + the §9 regression gates
│   └── latency.py                  # p50/p95 per stage of whole answers
│
├── scripts/                        # CLIs that call rag/ directly
│   ├── query_cli.py                # one retrieval, ranked chunks printed
│   ├── latency_cli.py              # whole-answer latency per stage
│   ├── reembed_cli.py              # re-enqueue sources after an embedding switch (D38)
│   ├── ingest_cli.py               # (empty) — planned
│   └── seed_eval.py                # (empty) — planned
│
├── tests/
│   ├── conftest.py                 # in-memory SQLite, dev-token helpers, tracing forced off
│   ├── unit/                       # api · common · eval · models · rag · repo · services · workers
│   └── integration/                # real Postgres/Qdrant/MinIO/Redis; each file skips when its dependency is down
│
├── web/                            # Next.js 16 · React 19 · Tailwind 4 test client (D43)
│   ├── app/                        # /, /notebooks/[id], /usage, /admin/*, api/[...path] proxy
│   ├── components/                 # chat panel, sources panel, source viewer, admin tables…
│   └── lib/                        # API client, SSE thread store, token store (D44)
│
└── docs/                           # this document and its siblings; superpowers/ holds specs and plans
```

An `(empty)` file is a planned module, not a bug. Everything Python lives under `src/`; `eval/`, `scripts/` and `tests/` sit at the repo root and import from it through `pythonpath = ["."]`.

### 3.1 Dependency Rule (Enforced)

```
src/rag/    →  imports: pydantic, langchain, qdrant_client, ollama, standard lib
                        (+ neo4j driver in Phase 8 — a client library, same category as qdrant_client)
              NEVER imports from: src/api/, src/workers/, src/services/ (except src/services/llm/, D27),
                                   fastapi, sqlalchemy

src/models/ →  imports: sqlalchemy
              shared across api/, workers/, services/ — but NOT imported by rag/

src/api/    →  imports: src/rag/, src/models/, src/services/
              NEVER imported by: src/rag/

src/workers/→  imports: src/rag/, src/models/, src/services/, src/repo/, src/common/
              NEVER imported by: src/rag/, src/api/

src/repo/   →  imports: sqlalchemy, src/models/, api.dependencies.SessionDep (for the Annotated DI alias)
              NEVER imported by: src/rag/

src/common/ →  imports: structlog, opentelemetry/phoenix, src/config.py
              NEVER imported by: src/rag/ (tracing reaches the engine by instrumentation, D36)

src/services/agent_answers.py, src/agents/   (D47, partly built)
            →  imports: langgraph, langchain.agents, src/rag/, src/services/llm/, src/common/tracing.py
              the ONLY modules that may import langgraph or langchain.agents — never src/rag/,
              never src/services/llm/ (it must stay a leaf)

eval/       →  imports: src/rag/, src/services/llm/, src/config.py, src/common/tracing.py (no API, no DB)
scripts/    →  imports: src/rag/ + config; reembed_cli.py also models/repo/services
              (it re-enqueues rows); latency_cli.py builds the API's answer engine
```

The engine-side column is what matters: `eval/` and `query_cli.py` exercise retrieval with no web server and no database. The two scripts that reach further are operational tools that act on application state — re-enqueueing sources, timing the whole answer path — not measurements of `rag/`.

The `rag/` boundary is strict. It takes plain Python objects (Pydantic models from `rag/schemas.py`) and returns plain Python objects. It never touches the database, never reads from object storage, never enqueues jobs. The caller (API route, worker, CLI script, eval harness) handles all infrastructure before calling into `rag/`.

**One named exception: `src/services/llm/`** (§8.3, D27). The LLM client is shared by every caller, and `rag/` imports it directly rather than through an interface of its own. That is allowed only because the package is a leaf — it imports no web framework, no ORM, nothing from `api/`, `workers/` or `models/`, no other `services/` module, and never calls `get_settings()`. Anything it imports, `rag/` and `eval/` import too, so the moment it stops being a leaf the exception is void.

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
| id | UUID | PK, default uuid4 | Also the `{source_id}` segment of the object storage key |
| notebook_id | UUID | FK → notebooks.id, NOT NULL | CASCADE on notebook delete |
| filename | VARCHAR(500) | NOT NULL | The original filename for an upload; **the URL as submitted** for a web source. A URL longer than 500 characters is rejected with `422` rather than truncated — a truncated URL is an unusable citation |
| source_type | ENUM('pdf','web','text') | NOT NULL | Determines loader + chunker selection. Stored as VARCHAR + CHECK rather than a native PostgreSQL enum, so the same DDL renders on the in-memory SQLite the unit suite runs on; the CHECK clause is generated from the Python enum (`enum_check_clause`) rather than hand-typed, because a literal `IN (...)` list is a copy of the vocabulary that nothing keeps in sync |
| content_hash | VARCHAR(64) | NOT NULL | SHA-256. Of the **file bytes** for an upload; of the **normalized URL** for a web source (§6.2, D23) |
| file_size_bytes | BIGINT | NOT NULL, ≥ 0 | Checked against `ingestion.max_file_size_mb` on upload. `0` at submit time for a web source — nothing has been fetched yet — and rewritten by the worker to the size of the archived page |
| storage_key | VARCHAR(500) | NOT NULL | `{notebook_id}/{source_id}/{filename}` for an upload, written *before* the row is committed. For a web source the *directory* is fixed at submit and the leaf depends on what the fetch returned — `source.html` or `source.md` (§4.3, §5.1) — so the worker may correct this column when it writes the archive |
| status | ENUM | NOT NULL, default 'pending' | See SourceStatus below |
| error_message | TEXT | NULLABLE | Populated on failure |
| chunk_count | INTEGER | NOT NULL, default 0, ≥ 0 | `0` until the worker finishes. NOT NULL because "not ingested yet" and "unknown" are the same fact here, and a nullable counter makes every reader handle a state that never means anything different |
| metadata_json | JSONB | NULLABLE | Source-level facts worth keeping after the LoadedDocument is discarded. `page_count`, `title` for a PDF; `url`, `final_url`, `title`, `content_type`, `fetch_method`, `fetched_at`, `content_sha256` for a web source |
| created_at | TIMESTAMP(tz) | NOT NULL, default now() | |
| updated_at | TIMESTAMP(tz) | NOT NULL, auto-update | |

**SourceStatus enum:** `pending` → `processing` → `processed` | `failed`. The terminal success state is `processed`, not `completed`: `completed` is the vocabulary of `ingestion_jobs.status`, and keeping the two words apart means a log line or a dashboard filter naming one can never be read as describing the other.

**Unique constraint:** `(notebook_id, content_hash)` — per notebook, not global. A global unique would let one user's upload block every other user's, and hand a stranger's source id to the duplicate check.

**Indexes:**

- `(notebook_id, status)` — the source panel's "what is still pending in this notebook" query.
- `(notebook_id, updated_at, id)` — every listing is `WHERE notebook_id = ? ORDER BY updated_at DESC, id DESC` under LIMIT/OFFSET. `id` is in the index because it is the tiebreak: stopping at `updated_at` leaves rows written in the same clock tick unordered, and an OFFSET page over an unstable sort repeats one row while skipping another. Stored ascending — both sort keys are reversed together, so the planner walks the index backwards instead of needing a DESC copy.

**What a web source is in this schema.** There is no `web_sources` table and no `url` column. A URL submission produces an ordinary `sources` row with `source_type = 'web'`; the three URL-shaped facts are deliberately kept apart rather than duplicated:

| Where | Which URL | Written by |
|---|---|---|
| `filename` | Exactly what the user submitted — the display string, and what a citation shows | API, at submit |
| `metadata_json.url` | The normalized form (§6.2) — the string `content_hash` was computed over | API, at submit |
| `metadata_json.final_url` | Where the fetch actually landed after redirects — what the archived bytes are | Worker, after fetch |

A dedicated `url` column would be NULL for two of the three source types and would still not hold more than one of these three.

#### ingestion_jobs

| Column | Type | Constraints | Notes |
|---|---|---|---|
| id | UUID | PK, default uuid4 | |
| source_id | UUID | FK → sources.id, NOT NULL, ON DELETE CASCADE | One row per ingestion **attempt**, not one row per source |
| status | ENUM | NOT NULL | See JobStatus below |
| retry_count | INTEGER | NOT NULL, default 0 | This attempt's ordinal (ARQ's `job_try` at the time), not a running total |
| max_retries | INTEGER | NOT NULL, default 3 | |
| error_message | TEXT | NULLABLE | This attempt's error, if any |
| error_type | VARCHAR(64) | NULLABLE | Exception class name, e.g. `LoaderError` — same convention as `llm_calls.error_type` |
| queued_at | TIMESTAMP(tz) | NOT NULL, default now() | |
| started_at | TIMESTAMP(tz) | NULLABLE | Set when worker picks up job |
| completed_at | TIMESTAMP(tz) | NULLABLE | Set on success or this attempt's final failure |

**JobStatus enum:** `queued` → `running` → `completed` | `failed` | `dead` (exceeded max_retries)

**Why this earns its place now (D26).** The reasoning above held as long as nothing needed history *across* attempts. That stopped being true once the error taxonomy work needed to tell a corrupt-PDF's first failure apart from its last: `job_try` and `sources.error_message` are both overwritten in place on every retry, so once a second attempt runs, what the first attempt's error was becomes unrecoverable. `ingestion_jobs` fixes that by giving every attempt its own row — `error_message`/`error_type` per attempt, queryable from Postgres for a future admin view — at the cost this table was deferred to avoid: a second copy of per-attempt state, written by hand instead of owned by Redis. That cost is worth paying because the thing being kept in sync is per-attempt *history*, which Redis discards the moment a job finishes; ARQ's `job_try` only ever describes the attempt in flight.

#### chat_sessions

A conversation is a **tree** (D40): a question hangs off the answer it was asked after, a question has one or more answers (retries), and an edited question is a sibling on the same parent (D41). The session holds one pointer into that tree; the transcript is the path from the root to it.

| Column | Type | Constraints | Notes |
|---|---|---|---|
| id | UUID | PK, default uuid4 | |
| notebook_id | UUID | FK → notebooks.id, NOT NULL, ON DELETE CASCADE | No owner column of its own — ownership is inherited from the notebook (D18) |
| title | VARCHAR(255) | NULLABLE | Written from the first answered question (D37) or set by the user |
| active_answer_id | UUID | FK → chat_answers.id, NULLABLE, ON DELETE SET NULL, `use_alter` | Which branch is the conversation right now. One pointer rather than an `is_active` flag per answer, so "two branches active at once" is unrepresentable rather than merely forbidden. `use_alter` because session → answer → message → session is a cycle |
| created_at | TIMESTAMP(tz) | NOT NULL, default now() | |
| updated_at | TIMESTAMP(tz) | NOT NULL, auto-update | "Last active": bumped by every question and answer appended to the session as well as by a rename, because the column's `onupdate` alone fires only when the session row itself is written. The session list is ordered by it, newest first |

**Index:** `(notebook_id, updated_at)`.

#### chat_messages

Questions only. There is no `role` column and no assistant row (D40): a question has exactly one text, an answer has N, and forcing both into one table is what made branching hard.

| Column | Type | Constraints | Notes |
|---|---|---|---|
| id | UUID | PK, default uuid4 | |
| session_id | UUID | FK → chat_sessions.id, NOT NULL, ON DELETE CASCADE | |
| parent_answer_id | UUID | FK → chat_answers.id, NULLABLE, ON DELETE CASCADE, `use_alter`, indexed | The answer this question was asked after. NULL for a session's first question. Two questions with the same parent are edits of one another (D41) |
| content | TEXT | NOT NULL | The question text |
| depth | INTEGER | NOT NULL, CHECK ≥ 1 | Display only ("turn 3"). Not unique and not a sort key: two branches both have a depth 3. It replaced `position`, which was both the order and a uniqueness constraint and means nothing in a tree |
| created_at / updated_at | TIMESTAMP(tz) | NOT NULL, default now() | `(created_at, id)` numbers a question's edits |

**Index:** `(session_id, depth)`.

#### chat_answers

One attempt at answering one question. Retrying adds a row, never replaces one.

| Column | Type | Constraints | Notes |
|---|---|---|---|
| id | UUID | PK, default uuid4 | |
| message_id | UUID | FK → chat_messages.id, NOT NULL, ON DELETE CASCADE | The question answered |
| variant_index | INTEGER | NOT NULL, CHECK ≥ 1, UNIQUE(message_id, variant_index) | 1 for the first answer, 2 for the first retry. What the UI renders as `‹ 2/3 ›`, so it survives a reload independently of row order |
| content | TEXT | NOT NULL | Raw answer text with `[n]` markers |
| model_name | VARCHAR(100) | NULLABLE | Which LLM generated it |
| stopped | BOOLEAN | NOT NULL, default false | True when the user pressed Stop. Without it a truncated answer is indistinguishable from a short one — which matters reading a transcript back, and when judging answer quality offline |
| retrieved_chunks_json | JSONB | NULLABLE | Snapshot of everything retrieval returned, cited or not. The one JSON column here on purpose — diagnostic data a human reads while debugging a bad answer, never queried (D34) |
| tool_calls | JSONB | NULLABLE | The agent engine's tool calls, one entry per `tool` event `id` as the stream left it (§6.2); a call still running when the answer was saved is `stopped`. NULL for the RAG engine. Rendered with the answer, never queried — JSON for the same reason as `retrieved_chunks_json` |
| created_at / updated_at | TIMESTAMP(tz) | NOT NULL, default now() | The descent rule "go down to the tip" breaks ties on it |

Citations are **not** a column on this table. See `chat_citations` below and D34.

#### chat_citations

One claim inside an answer. It hangs off the answer, not the question, so two variants of one question keep their own citations (D40).

| Column | Type | Constraints | Notes |
|---|---|---|---|
| id | UUID | PK, default uuid4 | |
| answer_id | UUID | FK → chat_answers.id, NOT NULL, ON DELETE CASCADE | |
| ordinal | INTEGER | NOT NULL, CHECK ≥ 1, UNIQUE(answer_id, ordinal) | The `[1]`, `[2]` marker in the answer text, so the numbering survives a reload independently of row order. Two citations numbered `[1]` in one answer is a rendering bug the database refuses |
| claim | TEXT | NOT NULL | The specific factual claim |
| confidence | FLOAT | NOT NULL, CHECK 0.0 ≤ x ≤ 1.0 | Verifier confidence |
| verified | BOOLEAN | NOT NULL, default false | Did the verifier confirm support? |
| created_at / updated_at | TIMESTAMP(tz) | NOT NULL, default now() | |

#### chat_citation_chunks

The chunks supporting one claim — the join table every citation question groups by.

| Column | Type | Constraints | Notes |
|---|---|---|---|
| id | UUID | PK, default uuid4 | |
| citation_id | UUID | FK → chat_citations.id, NOT NULL, ON DELETE CASCADE | |
| chunk_id | UUID | NOT NULL | The Qdrant point id (D4). **No foreign key** — chunks live in Qdrant, and Postgres has no row to point at |
| source_id | UUID | FK → sources.id, NULLABLE, ON DELETE SET NULL, indexed | SET NULL for the reason `llm_calls` uses it: the answer was given, and deleting the document later must not quietly rewrite the transcript into one that cited nothing. Indexed because this is the column "which source is cited most" groups by |

#### llm_calls

The cost ledger. One row per attempted call to a chat model or an embedding model (D42), written by whichever entry point made the call. Design rationale and the code path that produces these rows are in §8.3.

| Column | Type | Constraints | Notes |
|---|---|---|---|
| id | UUID | PK, default uuid4 | |
| user_id | UUID | FK → users.id, NULLABLE, ON DELETE SET NULL | Who the spend is attributable to. Null for CLI and eval calls. SET NULL for the same reason as `notebook_id` — spend history outlives the account |
| notebook_id | UUID | FK → notebooks.id, NULLABLE, ON DELETE SET NULL | Null for calls made outside a notebook (CLI, eval). Set null rather than cascade — spend history outlives the notebook it was spent on |
| answer_id | UUID | FK → chat_answers.id, NULLABLE, ON DELETE SET NULL | The answer the call was spent on — the *answer*, not the question, so every retry is its own bill (D40). Null for a run that failed before its answer row existed |
| session_id | UUID | FK → chat_sessions.id, NULLABLE, ON DELETE SET NULL, indexed | The chat the call was spent in. Its own column rather than reached through `answer_id`: a failed run has no answer, yet its calls belong to the chat, and per-chat usage (`GET /notebooks/{id}/usage`) counts them |
| job_id | UUID | FK → ingestion_jobs.id, NULLABLE, ON DELETE SET NULL | Set for calls made inside a worker job |
| operation | VARCHAR(32) | NOT NULL | `condense_query` \| `query_rewrite` \| `hyde` \| `generate` \| `summarize` \| `title` \| `suggest_followups` \| `suggest_starters` (D45) \| `deep_search` \| `graph_extract` *(P8)* \| `judge` *(eval)* \| `embed_query` \| `embed_verify` \| `embed_documents` (D42) \| `agent_step` \| `agent_subagent` *(planned, D47)* |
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
  "notebook_id": "uuid",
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

**Point ID:** Deterministic UUID generated from `source_id + chunk_index` using UUID5 namespace. This ensures idempotent upserts — re-ingesting the same source replaces chunks in place. In place covers only the indexes the new run produces: a re-ingest yielding M chunks where there were N > M (a different chunker, a different `chunk_size`) overwrites 0..M-1, so `IngestionService.ingest` follows the upsert with `VectorStore.delete_source(notebook_id, source_id, from_index=M)` to remove the leftovers (D32).

`notebook_id` is stamped by `VectorStore.upsert_chunks`, not carried on `Chunk`: a chunker has no notebook to put there, and the store is handed one on every write. It is deliberately **not** part of the point ID (D4).

**Payload indexes:** `notebook_id` and `source_id`, both `PayloadSchemaType.UUID` (Qdrant ≥ 1.11). `ensure_collection` creates them on every call rather than only on creation, so a collection made before they existed gains them on its next ingest; re-creating an existing index is a no-op on the server.

**Scoping (D29):** every read — each search, and `get_chunks`, the read by point ID behind `GET /notebooks/{id}/chunks` — carries the notebook filter inside Qdrant. Every search carries `must: [notebook_id == <id>]`, plus `source_id ∈ source_ids` when a subset is requested, on every leg — the dense query, the sparse query, and each RRF prefetch as well as the fused query. The collection already isolates the notebook (D7); the filter is the second layer, so a wrongly resolved collection returns nothing rather than another notebook's chunks. Results are never filtered afterwards in Python: asking Qdrant for 10 and dropping 7 would return 3, and nothing downstream could tell a thin answer from a thin notebook. `source_ids=[]` selects nothing and returns no chunks without querying.

### 4.3 Object Storage Layout

```
bucket: workbooklm-uploads
│
├── {notebook_id}/
│   ├── {source_id}/
│   │   └── {original_filename}        # Upload: the raw file, untouched
│   ├── {source_id}/
│   │   └── source.html                # Web source (manual): the page, unmodified
│   ├── {source_id}/
│   │   └── source.md                  # Web source (jina / crawl4ai): Markdown, boilerplate already stripped
│   └── ...
```

Uploads keep their original filename for debuggability; the `{source_id}` directory prevents name collisions. Web sources use a fixed leaf instead, because their `filename` is a URL — slashes, query strings and percent-escapes are not a path segment, and a key derived from one would be neither readable nor stable. Which leaf depends on the fetch method (§5.1): `source.html` when the bytes are HTML, `source.md` when the reader already returned Markdown. The extension is not decoration — it is what tells a later reader, and the presigned download, what the archived bytes actually are.

Two writes, two orders, one rule — *the bytes exist before anything points at them*:

- **Upload:** object first, row second. A failure in between leaves an invisible orphan blob rather than a visible row pointing at nothing.
- **Web source:** the row is committed with a `storage_key` that has no object behind it yet, and the worker writes it after the fetch — correcting the leaf first if the method returned Markdown. The gap is real and bounded by the job: while `status` is `pending` or `processing`, `GET /sources/{id}/download` has nothing to sign and answers `409` rather than a presigned URL to a 404, which is also why rewriting the key in that window is safe.

The bucket structure mirrors the relational hierarchy, so deleting a notebook is a single `delete_prefix({notebook_id}/)`.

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
| WebLoader | httpx + trafilatura, optionally Jina Reader or Crawl4AI | `fetch()` retrieves the page through one of three methods (below); `load()` parses whatever was archived — trafilatura over HTML (strips nav, footer, ads and cookie banners, keeps the `<h1>`–`<h6>` hierarchy), or the heading structure directly when the method already returned Markdown. |
| TextLoader | chardet + built-in | Detects encoding via chardet. Normalizes line endings. Splits on double newlines as paragraph boundaries. |

#### Fetching a web source

`WebLoader` is the only loader whose input does not exist when the job starts. It owns the retrieval as well as the parse (D24), and retrieval has **three interchangeable methods** (D25) because "read this page" is not one problem:

| Method | How | Costs | Use it when |
|---|---|---|---|
| `manual` *(default)* | httpx GET → raw HTML → trafilatura | None. No third party, no browser, ~200ms | The page ships its content in the HTML. Most articles, docs and papers |
| `crawl4ai` | Headless Chromium renders the page; boilerplate is pruned by a `PruningContentFilter` and `fit_markdown` is archived, falling back to `raw_markdown` when the filter leaves nothing (crawl4ai does **not** clean its default output — `str(result.markdown)` is the raw page, nav and all) | A browser per fetch: seconds, hundreds of MB of RAM, a much larger local attack surface | The HTML is an empty shell and the text arrives by JavaScript |
| `jina` | GET `https://r.jina.ai/{url}` → Markdown | **The URL and the page content pass through a third party.** Network dependency, rate limits, possibly a key | Rendering is needed but running a browser is not wanted — and the content is not sensitive |

```python
class WebLoaderMethod(enum.StrEnum):
    MANUAL = "manual"
    CRAWL4AI = "crawl4ai"
    JINA = "jina"


class FetchedPage(BaseModel):
    """What one fetch produced, by whichever method. Lives in rag/schemas.py,
    like every other type that crosses the rag/ boundary."""

    url: str                      # the FINAL url, after redirects — what was actually read
    content: bytes                # exactly what came back, archived unmodified
    content_type: str | None      # "text/html" | "text/markdown" — decides how load() parses
    method: WebLoaderMethod       # which one produced this, recorded on the source


class WebLoader:
    def fetch(self, url: str, method: WebLoaderMethod | None = None) -> FetchedPage:
        """Retrieve the page. `method` defaults to ingestion.fetch_method.

        Every method, not just `manual`, raises LoaderError — never an HTTP
        exception — for:
          - a scheme other than http/https
          - a host resolving to a loopback, link-local, private or reserved
            address, re-checked on every redirect hop (a block that only
            inspects the submitted URL is worthless against a public host
            that 302s to 127.0.0.1)
          - a body exceeding ingestion.max_fetch_size_mb, enforced while
            streaming rather than from Content-Length, which is a claim
          - more than ingestion.max_fetch_redirects hops
          - a non-2xx status, or a content type that is neither HTML nor text
        """

    def load(self, file_path: Path, metadata: SourceMetadata) -> LoadedDocument:
        """Parse the ARCHIVED page. LoaderProtocol's signature, unchanged.

        Branches on what is in the file, not on how it got there: HTML goes
        through trafilatura; Markdown is parsed for its heading structure
        directly, because a reader that already produced `## Heading` has done
        the work trafilatura would be guessing at.
        """
```

**Three methods, one archive.** The worker writes `content` to object storage before parsing, whatever produced it, so `load()` always reads a durable file and a re-ingest reproduces the page as it was on the day it was added rather than silently substituting a page that has since changed. It is also the only reason `GET /sources/{id}/download` can return anything for a web source. What differs is the leaf name: `source.html` for `manual`, `source.md` for a method that returned Markdown. The API reserves the `.html` default at submit; the worker corrects `storage_key` when it writes, which is safe because nothing can read the key while the source is still `pending` (§4.3). `metadata_json.fetch_method` records which method produced the archive — without it, "why does this source have no headings" is unanswerable six weeks later.

**Choosing a method.** `ingestion.fetch_method` sets the default and the `method` argument overrides it per call. Automatic escalation — `manual` first, retry with the configured fallback when the extracted text comes back implausibly short for a page that returned 200 — is the intended behavior and is *(planned)*; until it lands, a JavaScript-only page fails visibly as a source with almost no chunks rather than quietly re-fetching.

`fetch()` performs network I/O from inside `rag/`, and that is allowed: the dependency rule (§3.1) forbids `fastapi` and `sqlalchemy` under `rag/`, not I/O. This class still touches no database, no object storage and no request context. Reading a document is what a loader is for — for a web page, where the document lives is the only thing that differs, and the rules that govern getting it (timeouts, redirect policy, size cap, address blocklist, user agent) belong beside the parser that depends on them rather than copied into every caller. `crawl4ai` and the Jina client are **optional dependencies**: importing them lazily inside their branch keeps a worker that only ever uses `manual` from installing Chromium.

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
    if source_type in ("pdf", "web"):
        return StructuralChunker(source_type)  # tables handled inside (D30)
    return RecursiveChunker(source_type)
```

PDF and web share one chunker because both loaders produce blocks through the same `markdown.to_blocks`: the chunker sees the same typed HEADING / PARAGRAPH / TABLE input from either, and only `page_number` vs `url` differs. `text` stays on `RecursiveChunker` — a plain-text file has no headings to follow.

**Tables are atomic inside `StructuralChunker` (D30).** A TABLE block never shares a chunk with prose. One that fits the budget is its own chunk; one that does not is cut between rows by `table.split_table`, with the header row and the `|---|` separator repeated on every piece and no overlap between pieces. Every table chunk opens with its `section_path` rendered as `A > B` — the nearest thing to a caption the loader provides (proposal §7.3); no paragraph is guessed to be the caption. A single row longer than the budget is kept whole and over budget rather than cut into something that is no longer a row.

**Offsets.** Both chunkers set `char_start`/`char_end`: a half-open range of `LoadedDocument.canonical()` (block texts verbatim, joined by `"\n\n"`), the coordinate system evaluation labels use. They are carried through splitting as `(text, start, end)` spans — `canonical[start:end] == text` for every piece — and never recovered with `find`, which returns the first occurrence of repeated text and fails outright on re-joined text. A hard cut slices the string at `decode_with_offsets` positions rather than decoding token slices, so a cut through a multi-byte character cannot shift later offsets. `validate_chunk` rejects a half-set or empty range; both fields stay optional so points stored before them still load.

**`section_path` is never empty for pdf and web (D31).** Text before the first heading — a cover page, or a whole web page with no headings — is rooted at `[document.title]` by `chunkers/base.py::rooted_section_path`, which both chunkers call, so the baseline still validates when eval forces it onto these sources. Only an empty path is rooted; a headed path is not prefixed with the title. `text` keeps `[]`: a .txt file has no headings, and its only title is its filename.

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

#### RetrievalPipeline

`RetrievalPipeline.aretrieve` in `rag/retrieval/pipeline.py` is plain async code — one method calling one helper per stage — not a LangGraph `StateGraph` as first designed (D5, amended). Every stage is a `RetrievalConfig` field rather than a constructor flag, so `eval/` can run the same object under two configs and attribute the difference to one variable, and each stage is timed into `StageTimings`. Step-by-step visibility, the reason LangGraph was chosen, comes from Phoenix tracing instead (D36, D39). Reranking is a protocol with no implementation yet, so `rerank_strategy` must stay `"none"`; the pipeline raises on any other value rather than silently skipping the stage.

```
                ┌────────────────┐
                │  User Query    │
                │  + notebook_id │
                │  + source_ids? │
                │  + chat history│
                └───────┬────────┘
                        │
                ┌───────▼────────┐
                │  Condense      │
                │  (history only)│
                │  follow-up →   │
                │  standalone    │
                └───────┬────────┘
                        │ standalone query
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
                │  Filter (in    │
                │  Qdrant, every │
                │  leg): notebook│
                │  + source_ids? │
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
                        ▼
                  RetrievalResult
```

There is no filter stage after search. Scoping — the notebook always, a source subset when `source_ids` is given — is a condition on the Qdrant query itself (§4.2, D29), so `dense_top_k` / `sparse_top_k` count only chunks that were allowed to match. An earlier version of this diagram placed a "Metadata Filter" after reranking; that is post-filtering, and it shrinks the result below top-k without any signal that it did.

**No human gate exists in this pipeline.** Q&A is synchronous and token-streamed (D8), so a node that suspended the run to ask a question would terminate the stream mid-sentence. Retrieval uncertainty surfaces as flagged citations (§5.3) and, once the response completes, as a `low_confidence_answer` observation in the review queue (`hitl.md` §6.4). Gates appear only in the ingestion and graph-build pipelines.

#### Pipeline State

There is no state object threaded through nodes. What a caller gets back is the `RetrievalResult`, which carries every intermediate a debugger or the eval harness needs:

```python
class RetrievalResult(BaseModel):
    chunks: list[ScoredChunk]          # after fusion, rerank and the final_top_k cut
    original_query: str
    standalone_query: str              # original_query made self-contained by the condenser
    rewritten_query: list[str]         # what was actually searched for
    config: RetrievalConfig
    timings: StageTimings              # condense / rewrite / embed / search / rerank ms
    candidate_count: int               # candidates before rerank and the final cut
    source_ids: list[uuid.UUID] | None = None   # subset applied inside Qdrant (D29); None = all
```

#### RetrievalConfig

```python
class RetrievalConfig(BaseModel):
    condense_history_max_tokens: int = 2000   # cl100k budget of history to condense with; 0 = off
    rewrite_strategy: Literal["hyde", "multi-query", "none"] = "hyde"
    multi_query_count: int = 3
    dense_enabled: bool = True
    dense_top_k: int = 10                     # candidates from dense search per query
    sparse_enabled: bool = True
    sparse_top_k: int = 10                    # candidates from sparse (BM25) search per query
    fusion_strategy: Literal["rrf", "none"] = "rrf"   # "none" only valid with one leg enabled
    rrf_k: int = 60
    rerank_strategy: Literal["cohere", "bge", "none"] = "none"   # no reranker implemented yet
    rerank_top_k: int = 5
    rerank_threshold: float = 0.0
    final_top_k: int = 10
```

The defaults mirror `InferenceSettings`; the API and worker map settings onto this object, and `rag/` never reads configuration itself.

#### Query Condensing

A follow-up — "and the second one?" — means nothing to BM25, to an embedding or to a cross-encoder. When the caller passes chat history, `RetrievalPipeline` first hands the question and the conversation to a `QueryCondenserProtocol` (`rag/retrieval/query_condenser.py`), which returns the question made self-contained. Everything after it works from that standalone question: the rewriter, the search itself when `rewrite_strategy = "none"`, and the reranker. `RetrievalResult` keeps both — `original_query` is what the user typed, `standalone_query` is what was retrieved for.

```python
class ChatTurn(BaseModel):                # rag/schemas.py — the route maps ChatMessage rows onto it
    role: Literal["user", "assistant"]
    content: str


class QueryCondenserProtocol(Protocol):
    async def acondense(
        self, query: str, history: list[ChatTurn], max_history_tokens: int
    ) -> str: ...
```

- **History budget.** `LLMQueryCondenser` reads the newest unbroken run of turns that fits `condense_history_max_tokens`, counted with tiktoken `cl100k_base` whatever the provider. It stops at the first turn that does not fit instead of skipping to an older one — a transcript with a hole reads as if nothing was said in between — and cuts a newest turn larger than the whole budget to its beginning rather than dropping the turn a follow-up most likely refers to.
- **Skipped when it cannot help.** No history, or a budget of `0`, means no call and `condense_ms = 0.0`, so single-turn eval runs are unaffected. With history the call is always made; only a model can tell a follow-up from a self-contained question, and the prompt returns the latter unchanged.
- **Degrades, never fails.** A failed or blank condense call falls back to the original question. The attempt is still in the ledger as operation `condense_query` (§8.3), because `LLMClient` recorded it before the exception reached the condenser.
- **Wiring is checked up front.** History passed with condensing on and no condenser raises `ValueError` before any network call, like every other stage a pipeline was not given the collaborator for.

Why this is a stage of its own rather than a mode of the rewriter, and why one tokenizer for every provider: D28.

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

`GenerationService` takes an `LLMClient` (`services/llm/`) rather than a raw `BaseChatModel` because every provider call in the system goes through that wrapper — it is where token usage, latency, and cost are captured (§8.3). `rag/` imports it directly, the one `services/` import the dependency rule allows (§3.1, D27), and receives it as a constructor argument so a test can pass a fake. The same substitution applies to `QueryRewriter` and `Summarizer`.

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
# workers/ingestion_worker.py

async def ingest_source(ctx: dict, source_id: str) -> None:
    """The ARQ task. One argument — everything else is a lookup, so a job that
    outlives a deploy cannot carry a stale copy of a row with it.

    1. Clear and bind structlog contextvars (job_id, job_try, source_id), so every
       line this job emits is attributable without threading a logger through the
       call stack. Cleared first: correct even if the job is ever awaited inline
       from a test rather than scheduled as its own task.
    2. Load the Source row (via SourceRepository on a worker-owned session), bind
       notebook_id, set status -> processing and COMMIT. The commit is the point:
       a polling client has to see `processing` while the rest of the job runs.
    3. Get the bytes onto local disk, which is the only step that differs by type:
         pdf | text -> storage.download(source.storage_key, tmp)
         web        -> page = WebLoader().fetch(metadata_json["url"])
                       storage.put(source.storage_key, page.content)
                       update file_size_bytes and metadata_json
                       (final_url, content_type, fetched_at, content_sha256)
    4. IngestionService.ingest(file_path, metadata) -> IngestionResult
    5. status -> processed, chunk_count set, commit. Delete the temp file.
    6. On exception:
         job_try >= queue.max_tries -> status = failed, error_message, re-raise
         otherwise                  -> raise Retry(defer=retry_delay * job_try)
                                       and leave the row in `processing`
       A source that is about to be retried is not a failed source; a red X that
       turns back into a spinner is worse than a spinner that takes a while.

    The worker process runs separately from the API. It imports from src/rag/,
    src/services/, src/repo/ and src/models/ — never from src/api/.
    """
```

**ARQ worker settings** (`workers/settings.py`) — every number comes from `QueueSettings`, so the queue is tuned in one place rather than in a class body:

```python
class WorkerSettings:
    functions = [
        func(
            ingest_source,
            name="ingest_source",              # the name the API enqueues by
            max_tries=settings.queue.max_tries,          # 3
            timeout=settings.queue.job_timeout_seconds,  # 20
        ),
    ]
    on_startup = startup      # opens Database, VectorStore, ObjectStorage (services/storage.py) into ctx
    on_shutdown = shutdown    # closes them
    redis_settings = QueueClient.get_redis_settings(settings.queue)
```

`job_timeout_seconds` is 20 in development because a stuck job should be obvious in seconds, not minutes. It is the first number to raise when real PDFs and real pages arrive — a 200-page scan with an OCR fallback will not finish inside it.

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
    ARQ task, enqueued after a source reaches status "processed".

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

**`IdentityVerifier` protocol** — the same structural-protocol pattern as `RerankerProtocol` and `UsageSink`. (Object storage deliberately has no protocol: MinIO and S3 differ by an endpoint, not by behavior.)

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
| Qdrant | One collection per notebook, `notebook_{id}`, and a `notebook_id` filter on every search | D7, D29 |
| Object storage | Key prefix `{notebook_id}/{source_id}/…` | §4.3 |
| Neo4j *(Phase 8)* | Every node carries `notebook_id`; every query is scoped by it | D13 |

Proving that the caller owns a notebook therefore secures the entire subtree beneath it. This is worth naming because it was not planned: per-notebook isolation was chosen for deletion simplicity and blast-radius control, and it turned out to be exactly the shape multi-tenancy needed. A design that had used one shared Qdrant collection with payload filters would be adding a user filter to every search call right now.

### 5.7 Agent Answer Engine (`src/services/agent_answers.py` — planned, D47)

> **Partly built.** The tool, the numbering, the stream translator, the ledger callback and
> `AgentAnswerEngine` exist (`src/agents/`, `services/agent_answers.py`). The harness
> constraints, the forcing middleware, citations on agent answers and the `chat.engine`
> switch do not. The implementation walk-through, with the state of each step, is
> `docs/guides/agent-engine-with-deepagents.md`.

`AgentAnswerEngine` answers a question with a tool-calling agent instead of the fixed
"retrieve once, generate once" of `RagAnswerEngine`. The agent can search again with a
query it wrote after reading the first results, split a comparison into two searches, or
stop after one. It is compiled once per engine with LangChain's `create_agent`, each
answer runs it with its own runtime context, and it is a second implementation of `AnswerEngineProtocol`. `chat.engine` picks between the two
engines in `api/app.py`. Everything the gateway does around an engine is unchanged:
`AnswerJob`, `ChatRunner`, the Redis Stream, persistence, the conversation tree,
titles and follow-ups. `RagAnswerEngine` stays the default until the agent passes the
judge metrics (`evaluation.md` §6).

```
AgentAnswerEngine.answer(question, notebook_id, history, source_ids, run)
  │
  ├─ once per engine: make_agent → create_agent(model=<the app's BaseChatModel>,
  │                   tools=[search_notebook], context_schema=AgentContext, ...)
  ├─ per answer: AgentContext(search=<scoped, traced aretrieve>, numbering=CitationNumbering)
  ├─ agent.astream(messages=history + question, context=AgentContext(...),
  │                stream_mode=["messages", "custom"], subgraphs=True,
  │                config={callbacks: [UsageCallbackHandler(run.usage)], recursion_limit})
  │     ├─ search_notebook(query) → stream_writer: status {"stage": "searching", "query"}
  │     │     → runtime.context.search(query) → RetrievalPipeline.aretrieve (scope bound by the engine)
  │     │     → ToolMessage(content="[n] title — text …",          ← what the model reads
  │     │                   artifact=[NumberedSource(n, chunk)…])  ← what the engine collects
  │     └─ final main-agent turn → token events
  └─ sources = union of every search_notebook artifact seen in the stream
        → rag/generation/citations.py over sources → citation (pending) → verifying
        → scored citation, exactly as RagAnswerEngine does
```

#### Retrieval is one tool, and the scope is not its argument

`search_notebook(query: str) -> str` is the agent's only project tool. It is a module-level
`@tool` with a second parameter, `runtime: ToolRuntime[AgentContext]`. `AgentContext`
(`agents/state.py`) is a frozen dataclass declared as the agent's `context_schema`, with
two fields:

- **`search`**: `async (query) -> Sequence[ScoredChunk]`. The engine builds it per answer
  (`AgentAnswerEngine._search`) around `RetrievalPipeline.aretrieve`, with the
  `notebook_id` the gateway has already authorized, the `source_ids`, the retrieval config
  and the `retrieve` span bound in. The tool never sees the scope; it only calls a search
  that is already scoped.
- **`numbering`**: the run's `CitationNumbering`.

The tool's own work is what is left: count the search, announce it, call
`runtime.context.search(query)`, number the hits and render them. It announces the search
with `runtime.stream_writer({"stage": "searching", "query": query})`, which the graph
emits as a `custom` stream part. So the tool depends on `AgentContext`, `NumberedSource`
and `format_source`, and on nothing in `services/` or `common/`. A unit test gives it a
context whose `search` is a plain async function.

LangChain injects `runtime` and leaves it out of the tool's argument schema, so the model
can set only `query`. If the scope were an argument, the model would choose which notebook
to search, and so would any instruction hidden in a document it has read. Runtime context
is the channel for this because it sits outside both the messages and the graph state:
the model cannot write it, and no tool can overwrite it. It also keeps the tool and the
compiled agent free of per-answer values, so the agent is built once per engine (`make_agent`
in `agents/agent.py`) rather than once per answer. The forcing middleware can read the same
context (`request.runtime.context.numbering`) when it needs the budgets. Constraint 8
(every search scoped inside Qdrant) holds because `search` calls the same
`RetrievalPipeline.aretrieve` with the same `_scope_filter`. A unit test asserts that the tool's argument schema has exactly one
property.

`search` runs the pipeline with **condensing and query expansion off**
(`followup_rewrite_enabled=False`, `query_expansion="none"`), because the agent writes
standalone queries itself. Each search is wrapped in the same `retrieve` span that
`RagAnswerEngine._retrieve` opens, so Phoenix shows what each search found. An empty
result is a string that tells the model nothing was found, with an empty artifact. It is
not an exception.

#### The tool returns its sources with its output

`search_notebook` is declared with `response_format="content_and_artifact"`. It returns a
pair, and LangChain puts the two halves of that pair on one `ToolMessage`:

- **`content`** is what the model reads: each passage as `[n] <title> — <text>`.
- **`artifact`** is what the engine reads: `list[NumberedSource]`, where each entry holds
  the number `n` and the `ScoredChunk` behind it, with chunk id, source id, text,
  metadata and the stored `dense_vector` (D46). The model never sees the artifact.

The sources of an answer are therefore **carried by the tool's output**, not looked up
afterwards. As the engine translates the stream, it collects the artifact of every
`search_notebook` `ToolMessage` it sees, in any namespace, so a subagent's searches count
too. It keeps each `n` once. That collected list is the answer's source list: citation
extraction and `CitationVerifier` receive it, `run.retrieved_chunks` (D34) and
`run.passages` are built from it, and `done.chunks_used_count` is its length. Nothing
outside the message stream has to be consulted, and a test can build the source list from
a scripted conversation alone.

One more property follows from the split: a middleware can see the
sources by reading the messages it is handed, without sharing an object with the tool.

#### One citation numbering per run

`[n]` has to mean the same chunk in every search result and in the final text. Numbering
is the one thing a tool call cannot do alone, because two searches would both start at
`[1]`. `CitationNumbering` (`agents/citations.py`) is the only mutable per-run state the
tool reads from its context. The context object itself stays frozen; the numbering behind
it changes. It maps a chunk id to its number, giving a new chunk the next number and
a chunk it has seen before its old one. It also counts searches against
`agent.max_searches` and tokens against `agent.context_token_budget`. Once either budget is
spent, the tool tells the model to answer with what it has. The numbering is not a source
list: it holds ids and counters, and the sources themselves travel in the artifacts.

Citation extraction (`extract_citations`, `claims_by_marker` and the claim helpers) lives
in `rag/generation/citations.py`, and verification in `CitationVerifier.session()`. Both
engines are meant to call them, so the rules for turning `[n]` into a `Citation` exist
once; today only `GenerationService` does.

#### The grounding invariant: no answer text before a source has arrived

`RagAnswerEngine` never calls the model without chunks (`NO_CONTEXT_ANSWER`). The agent
keeps that promise with two mechanisms, and both read the sources from tool results:

1. **Forced search.** A middleware (`agents/middlewares/`, `awrap_model_call`; not built yet)
   reads the `search_notebook` `ToolMessage`s in the request's messages. If none of them
   has a non-empty artifact, it sets `tool_choice` to `search_notebook`. If
   `agent.max_searches` of them exist and all are empty, it returns `NO_CONTEXT_ANSWER` as
   the model's response and makes no call. It holds no state of its own.
2. **The stream translator.** No `token` is published until a `search_notebook` artifact
   with at least one source has been collected. This covers a provider that ignores
   `tool_choice`, which some Ollama models do. If the run ends with no sources collected,
   the translator publishes `NO_CONTEXT_ANSWER` instead of whatever text the model wrote.

The first mechanism saves the model calls. The second is the one that guarantees the
invariant.

#### From graph stream to wire events

The agent streams everything: planning text, tool calls and subagent output. Only the
main agent's final turn is the answer.

| Graph stream item | Wire event |
|---|---|
| Main agent (`ns` empty), text chunk, no `tool_call_chunks` | `token` (buffered — below) |
| Anything under a `tools:` namespace (a subagent) | none; its result reaches the main agent as a tool message |
| `custom` part from `search_notebook` | `status {"stage": "searching", "query"}` (written by the tool) |
| `task` tool call (subagents only) | `status {"stage": "delegating"}` |
| `ToolMessage` | none |

The engine streams with `stream_mode=["messages", "custom"]`. The tool's `stream_writer`
part arrives in the graph stream itself, in order, just before its `ToolMessage`, so there
is no side queue to merge. Each main-agent turn is buffered until it shows what it is.
If it contains a tool call, the buffered text ("Let me look that up…") is dropped. If it
reaches the end of a sentence with no tool call, the buffer is flushed and the rest of
the turn streams live. `generating` is sent before the first flushed token. `retrieving`
is not sent, because `searching` replaces it.

#### Every model call on the ledger

`create_agent` holds the chat model, so its calls do not go through `LLMClient` (§8.3).
`UsageCallbackHandler` (`services/llm/callbacks.py`) closes that gap. It is a
`langchain_core` callback handler, passed in the run config and propagated by LangChain
into every nested runnable, including subagent graphs. It times each chat-model run, reads
the usage from its result, and records one `LLMUsage` into `run.usage` through the same
pricing and emit function that `LLMClient` uses. Main-agent calls are `agent_step`.
Calls whose run metadata names a subagent (`lc_agent_name`) are `agent_subagent`. A
cancelled run (Stop) records the calls that had started, as `LLMClient.astream` does. The
engine passes the app's `BaseChatModel` instance and never a `"provider:model"` string, so
the quirks in `factory.py` (`stream_usage`, `num_predict`) still apply.

#### The harness, kept small

`create_agent` with one tool and no middleware. Deep Agents was the first harness and was
dropped (D47, amended): it always added file-system and `task` tools, about 2.5k prompt
tokens per model turn, and each was a call a notebook Q&A never needs.

- **Tools:** `search_notebook` only. No file system, so text from an uploaded document —
  untrusted — has no path to a disk or to `execute`.
- **Subagents:** none. If they return, it is as a `task` tool of our own that runs a second
  `create_agent` graph with the same `search_notebook`. LangGraph merges the parent run's
  runtime into a nested graph, so its searches would read the same `AgentContext` and share
  its numbering. The translator already keeps a nested graph's text internal and still
  collects its sources; `delegating` stays reserved.
- **Small talk:** the prompt tells the agent not to search for a greeting, thanks or a
  question about itself. The translator lets such a reply through only when the run never
  searched and the reply is short (≤ 300 characters) and has no `[n]`; any other answer
  without sources becomes the abstention.
- **No checkpointer.** The conversation is a tree in Postgres (D40–D41), and retry and edit
  make branches that a `thread_id`-keyed checkpointer would not know about. History is sent
  in full each run, as `RagAnswerEngine` does.
- **Budgets:** `agent.recursion_limit` (graph steps) and `agent.max_searches` (tool calls,
  counted by the tool itself). Hitting the recursion limit raises `GraphRecursionError`,
  which `ChatRunner` turns into `error`.

`title` and `suggest_followups` delegate to the same `LLMSessionTitler` /
`LLMQuestionSuggester` that `RagAnswerEngine` uses. Neither needs an agent.

---

## 6. API Design

### 6.1 Route Summary

Routes are served at the root — there is no `/api/v1` prefix in the code; the web client reaches them as `/api/<path>` through its proxy (D43), which strips `/api`. Every route requires `Authorization: Bearer <firebase_id_token>` except `/health` and `/live` — a liveness probe that needs a token is not a liveness probe.

**There is no `/auth/login`, `/auth/callback`, `/auth/refresh` or `/auth/logout`.** Sign-in, token refresh and sign-out are client-side Firebase SDK operations. Their absence from this table is the fastest way to explain the design.

| Method | Path | Role | Description | Response |
|---|---|---|---|---|
| GET | `/me` | any | Current profile, role, notebook count | 200 + CurrentUser |
| POST | `/notebooks` | any | Create a notebook (owned by the caller) | 201 + Notebook |
| GET | `/notebooks` | any | List **the caller's** notebooks | 200 + Notebook[] |
| GET | `/notebooks/{id}` | owner | Get notebook detail (with source summary) | 200 + NotebookDetail |
| GET | `/notebooks/{id}/starter-questions` | owner | The questions an empty chat offers; enqueues a regeneration when they no longer match the processed sources (D45) | 200 + `{questions, status: ready\|pending\|off}` |
| PATCH | `/notebooks/{id}` | owner | Rename / edit description; only the keys sent are changed, `{"description": null}` clears it | 200 + NotebookDetail |
| DELETE | `/notebooks/{id}` | owner | Delete notebook + all sources + Qdrant collection + object-storage prefix, external stores first (D33) | 204 |
| POST | `/notebooks/{id}/sources` | owner | Upload a document (multipart) | 202 + `{source_id, status}` |
| POST | `/notebooks/{id}/add-url` | owner | Submit a URL as a source (JSON) | 202 + `{source_id, status}` |
| GET | `/notebooks/{id}/sources` | owner | List sources with status | 200 + Page[Source] |
| GET | `/notebooks/{id}/sources/status` | owner | Every source's ingest state in one unpaged, narrow response — the polling endpoint. `in_progress` is the stop condition | 200 + NotebookIngestStatus |
| GET | `/sources/{id}` | owner | Get source detail + status | 200 + Source |
| GET | `/sources/{id}/download` | owner | Redirect to a short-lived presigned URL for the stored bytes — the fetched page for a web source. `?inline=true` (the source viewer) signs the same object with `response-content-disposition: inline` and a `response-content-type` chosen from the stored suffix (`.pdf` → PDF, `.html` → HTML, `.md` → Markdown, else plain text, all UTF-8); the API still never carries the bytes. The viewer reads non-PDF objects with `fetch`, so the bucket must allow CORS GETs from the web origin — MinIO does by default, S3 needs a bucket CORS rule | 307 |
| DELETE | `/sources/{id}` | owner | Delete source + its chunks from Qdrant + its object-storage prefix, external stores first (D33) | 204 |
| POST | `/sources/{id}/reingest` | owner | Re-enqueue ingestion from any terminal state — `failed` (retry) or `processed` (re-chunk, D32). `pending`/`processing` → 409 `SOURCE_IN_PROGRESS` | 202 + `{source_id, status}` |
| POST | `/notebooks/{id}/chat` | owner | Ask a question; starts a run and returns the thread to read (D35) | 202 + `{thread_id, session_id}` |
| POST | `/chat/messages/{id}/retry` | owner | Answer a question again as a new variant of it, body `{source_ids?}` (D40). Busy session → 409 `CHAT_SESSION_BUSY` | 202 + `{thread_id, session_id}` |
| POST | `/chat/messages/{id}/edit` | owner | Ask a question again with new text, body `{message, source_ids?}`: a sibling question on the same parent, answered at once; the pointer moves to the parent immediately; never retitles the session (D41). Busy session → 409 | 202 + `{thread_id, session_id}` |
| PATCH | `/chat/sessions/{id}/active-answer` | owner | Switch to another answer attempt, body `{answer_id}`; descends to that branch's tip (D40) | 200 + session |
| PATCH | `/chat/sessions/{id}/active-question` | owner | Switch to another edit of a question, body `{message_id}`: its newest answer, then down to the tip (D41) | 200 + session |
| POST | `/chat/answers/{id}/suggestions` | owner | Follow-up questions for an answer (D45). The first call generates and stores them; later calls read them back. `[]` for a stopped or empty answer, without a model, or when generation failed or took over 15 s — nothing is stored then, so asking again retries. Another user's answer → 404 `CHAT_ANSWER_NOT_FOUND` | 200 + `{answer_id, questions}` |
| GET | `/chat/threads/{id}/events` | owner | Read a thread as SSE; `Last-Event-ID` resumes after a disconnect | 200 + SSE stream |
| DELETE | `/chat/threads/{id}` | owner | Stop an answer early; partial text is kept and the thread ends with `done` + `stopped: true` (D35) | 204 |
| POST | `/notebooks/{id}/chat/sessions` | owner | Open a conversation (title optional — normally written from the first question) | 201 + ChatSession |
| GET | `/notebooks/{id}/chat/sessions` | owner | List chat sessions, paged, newest first | 200 + Page[ChatSession] |
| GET | `/chat/sessions/{id}/messages` | owner | The active branch, root to `active_answer_id` (D40): questions and answers in order, each answer with its citations and `variant_index`/`variants`, each question with its edit siblings (D41) | 200 + ChatMessage[] (the whole branch, unpaged) |
| PATCH | `/chat/sessions/{id}` | owner | Rename a conversation | 200 + ChatSession |
| DELETE | `/chat/sessions/{id}` | owner | Delete a conversation; messages, citations and their chunks cascade in Postgres. Nothing to do in Qdrant or MinIO — a transcript owns no chunks and no bytes | 204 |
| GET | `/notebooks/{id}/chat/cited-sources` | owner | Which sources the notebook's answers lean on, most cited first (D34) | 200 + Page[{source_id, times_cited}] |
| GET | `/notebooks/{id}/chunks?ids=…` | owner | The passages behind a citation's chunk ids (1–20), read from Qdrant and scoped to the notebook inside it | 200 + `{items: Chunk[]}` |
| POST | `/notebooks/{id}/summary` *(planned)* | owner | Generate notebook summary (SSE stream) — `routes/summary.py` and `summarizer.py` are empty | 200 + SSE stream |
| POST | `/notebooks/{id}/deep-search` *(planned)* | owner | Search the web for sources | 200 + SearchResult[] |
| POST | `/notebooks/{id}/deep-search/ingest` *(planned)* | owner | Ingest selected search results | 202 + Source[] |
| GET | `/notebooks/{id}/usage` | owner | LLM token and cost totals for the notebook, by operation and by chat | 200 + NotebookUsageReport |
| GET | `/me/usage` | user | The caller's LLM spend, by notebook (deleted notebooks in one `null` bucket) and by operation | 200 + AccountUsageReport |
| GET | `/admin/users` | admin | List users with notebook and spend totals | 200 + AdminUser[] |
| PATCH | `/admin/users/{id}` | admin | Set `role` and/or `is_active` | 200 + AdminUser |
| GET | `/admin/notebooks` | admin | All notebooks, with owner | 200 + AdminNotebook[] |
| GET | `/admin/usage` | admin | System-wide cost, grouped by user, model, or operation | 200 + AdminUsageReport |
| GET | `/admin/audit` | admin | The `admin_actions` log, filterable by admin and target | 200 + AdminAction[] |
| GET | `/health` | **none** | Per-dependency health — every client in `MANAGED_CLIENTS`: Postgres, Qdrant, object storage, the ARQ queue and the chat stream (both Redis) | 200 all up, 503 any down |
| GET | `/live` | **none** | Liveness check — touches no dependency | 200 |
| POST | `/notebooks/{id}/graph/build` *(Phase 8)* | owner | Enable graph + enqueue build for all processed sources | 202 + GraphBuildStatus |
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
```

There is no `source_type` field. It is derived from the filename extension (`EXTENSION_TO_SOURCE_TYPE` in `models/source.py`), never from the multipart part's `Content-Type` — that header is whatever the client claimed the bytes were, and making it the vocabulary would let an unverified string decide which loader runs.

**Response (202):**

```json
{
  "source_id": "uuid",
  "status": "pending"
}
```

Two fields, deliberately. The row is not finished — `chunk_count`, `metadata_json` and the terminal status are the worker's to write — so returning a full Source here would hand the client a snapshot that is stale before it renders. `GET /sources/{id}` is the one shape that describes a source at every stage of its life, and it is what the client polls anyway.

**Errors:** `409 SOURCE_DUPLICATE`, `413 SOURCE_TOO_LARGE`, `422 SOURCE_UNSUPPORTED_TYPE`, `422 SOURCE_LIMIT_REACHED`, `500 SOURCE_UPLOAD_FAILED`.

#### POST /notebooks/{id}/add-url (URL Submission)

```json
{
  "url": "https://example.com/article"
}
```

**Response (202):** identical to the upload — `{ "source_id": "uuid", "status": "pending" }`.

A separate path rather than a second body shape on `/sources` (D22), and `source_type` is not a field: this endpoint produces `web` sources and nothing else, so accepting the value would only create a way for a client to contradict the path it called.

**What this request does not do: fetch the page.** It validates the scheme (`http`/`https`), that the URL parses and has a host and a valid port, that it carries no username or password (the URL becomes the source's visible name, and stripping credentials silently would fetch a different page than the one meant), that it is ≤ 500 characters both as submitted and after normalization (the length of `sources.filename`), and the per-notebook source cap; then it normalizes the URL, hashes it, writes a `pending` row and enqueues. Everything else about the URL is unknown until the worker runs, and a fetch failure is reported the way every other ingestion failure is — `status = failed` with an `error_message` — not as a synchronous error here. An earlier draft (UC-1b step 4) sent a `HEAD` request with a 5s timeout to check reachability: it was dropped because it puts a third-party network call in a request path, fetches the site twice, opens the SSRF surface inside the API process instead of the worker, and still cannot promise the page is reachable a second later when the job actually runs.

**URL normalization.** This is the string `content_hash` is computed over (D23), and therefore the exact definition of "this link is already in the notebook":

| Rule | Example |
|---|---|
| Lowercase the scheme and host | `HTTPS://Example.COM/a` → `https://example.com/a` |
| Drop the default port | `https://example.com:443/a` → `https://example.com/a` |
| Drop the fragment | `.../article#section-2` → `.../article` |
| Strip one trailing slash from a non-empty path (a bare `/` becomes empty) | `.../article/` → `.../article`; `https://example.com/` → `https://example.com` |
| Drop known tracking parameters (`utm_*`, `fbclid`, `gclid`, `mc_eid`) | `?utm_source=x&id=7` → `?id=7` |
| Sort the remaining query parameters by key, stably (a repeated key keeps its order) | `?b=2&a=1` → `?a=1&b=2`; `?a=2&a=1` unchanged |

The rest of the query string is kept: on a large part of the web, `?id=7` *is* the document. Note what normalization does **not** attempt — following redirects, resolving `www.`, or comparing page content. Two URLs that differ after these rules are two sources, even if they serve the same article (D23).

**Errors:** `409 SOURCE_DUPLICATE` (this link is already in the notebook), `422 SOURCE_INVALID_URL` (the message says which rule failed), `422 SOURCE_LIMIT_REACHED`.

Until the worker has fetched and archived the page, the source has a reserved `storage_key` and no object: `GET /sources/{id}/download` answers `409 SOURCE_UNAVAILABLE` for it rather than signing a URL to nothing. Implemented by `SourceIntakeService.accept_url` and `normalize_url` in `services/sources.py`.

#### POST /notebooks/{id}/chat

Starts an answer. It does **not** carry one: the run is decoupled from the request
that asked for it (D35), so this returns the thread to read and nothing else.

```json
{
  "message": "What are the key architectural decisions?",
  "session_id": "uuid | null",
  "source_ids": ["uuid", "..."]
}
```

`source_ids` is optional: omitted or `null` answers from every source of the notebook;
a list scopes retrieval to those sources, applied inside Qdrant on every leg (D29). An
empty list is `422` — it would retrieve nothing. Ids are not checked against the
notebook: the Qdrant filter carries `notebook_id` too, so a foreign id matches nothing.
The selection is per question, not stored on the session; the web UI keeps it per
notebook in the browser and sends it with each question.

**Response (202):**

```json
{
  "thread_id": "uuid",
  "session_id": "uuid"
}
```

The question is committed before the run starts, so a client that refreshes
immediately sees what it asked rather than an empty session. The flip side is that a
run which fails leaves that question with no answer after it. The row stays — the user
did ask it, and `GET /chat/sessions/{id}/messages` returns it as it is — but the history
the next run hands the model holds answered turns only: an unanswered question, or one
whose answer was stopped before its first token, is left out together with that empty
answer. Kept in, it would read as two questions in a row, and the condenser would fold
the dead one into the live one.

A session's first answered question also names it: the thread carries a `title` event before
`done` (below, D37). The response itself never waits for the title.

`session_id` must name a session of **this** notebook. One owned by the caller in
another notebook is `404 CHAT_SESSION_NOT_FOUND`, the same as a session that does not
exist — continuing it here would retrieve from one corpus and write the turn into
another notebook's history.

#### GET /chat/threads/{thread_id}/events

The thread as SSE. Sends `Last-Event-ID` to resume — `EventSource` does this
automatically on reconnect — or omits it to replay from the beginning. Every frame
carries an `id:`, which is the value that comes back in that header.

**Response (SSE stream):**

```
id: 1728044100000-0
event: status
data: {"stage": "retrieving"}

id: 1728044100100-0
event: token
data: {"text": "The"}

id: 1728044100140-0
event: token
data: {"text": " key"}

...

id: 1728044103100-0
event: citation
data: {"index": 1, "claim": "The system uses event-driven architecture", "source_chunk_ids": ["chunk_uuid"], "source_ids": ["source_uuid"], "confidence": 0.0, "verified": false, "pending": true}

id: 1728044103120-0
event: answered
data: {"session_id": "uuid", "answer_id": "uuid"}

id: 1728044103150-0
event: title
data: {"session_id": "uuid", "title": "Key architectural decisions"}

id: 1728044103160-0
event: status
data: {"stage": "verifying"}

id: 1728044103180-0
event: citation
data: {"index": 1, "claim": "The system uses event-driven architecture", "source_chunk_ids": ["chunk_uuid"], "source_ids": ["source_uuid"], "confidence": 0.92, "verified": true, "pending": false}

id: 1728044103200-0
event: done
data: {"session_id": "uuid", "answer_id": "uuid", "generation_time_ms": 3200, "model_name": "gpt-4o-mini", "chunks_used_count": 5, "stopped": false}
```

**The eight events.** A client that handles these handles every answer. A client
that ignores `answered` and the scored copies of `citation` still works: it reads every
citation as unverified until `done`, then reloads the message with its scores.

| Event | Payload | Meaning |
|---|---|---|
| `status` | `{"stage": "retrieving" \| "generating" \| "verifying"}`; with the agent engine (D47, planned) also `{"stage": "searching", "query": "..."}` once per search and `{"stage": "delegating"}` when a subagent starts | Progress, for a UI that wants to say what is happening. Optional and repeatable; never required to appear. The agent engine sends `searching` in place of `retrieving`, possibly several times. A client that doesn't know a stage should ignore it |
| `tool` | `{"id", "name", "state": "running" \| "done" \| "error", "input"?, "output"?}` | Agent engine only: one tool call's progress, for a UI that shows a tool log. `id` is the model's tool-call id; merge events by it. `running` is sent when the call starts and again from `search_notebook` with `input: {"query"}`; the last event is `done` or `error` with `output` — `{"hits", "sources": [{"index", "source_id", "chunk_id", "text"}]}` for a search, `{"text"}` otherwise, texts cut to 300 characters. Includes a subagent's searches. Saved merged, one entry per `id`, to `chat_answers.tool_calls` and returned as `tool_calls` by `GET /chat/sessions/{id}/messages`; a call still `running` when the answer was saved is stored as `stopped`. A client that ignores it loses nothing |
| `token` | `{"text": "..."}` | One piece of the answer. Concatenate in order; the text includes its own spacing |
| `citation` | `{"index", "claim", "source_chunk_ids", "source_ids", "confidence", "verified", "pending"}` | One claim and what supports it. `index` is the `[n]` marker in the answer text, and there is exactly one citation per marker — a marker two sentences use is one citation naming both. `source_ids` is parallel to `source_chunk_ids` (chunk *i* came from source *i*), because a claim can rest on chunks from two documents. Stored relationally (D34). With verification on, each citation is sent twice: first `pending: true` (`verified: false` then means "not scored yet"), then, after `status: verifying`, the scored copy with `pending: false`, which replaces the one with the same `index`. The embeddings behind the score were started while the answer streamed, so most land right after `answered`; the score is written to `chat_citations` before `done` |
| `answered` | `{"session_id", "answer_id"}` | The text and the citations are final and persisted — sent after the last `citation`, before verification finishes. Not terminal, but a client may treat the answer as finished here: re-enable the composer, stop the typing indicator. A follow-up asked now sees this answer in its history. Exactly once per successful answer, before any scored `citation` |
| `title` | `{"session_id", "title"}` | At most once per session: on the thread of the session's first answered question, right after `answered`, when the session had no title. The title is already persisted, so `GET /notebooks/{id}/chat/sessions` returns it too. Generated by one `title` LLM call made alongside the answer; if that call fails or takes longer than 10 s after the answer ends, the title is the question cut to 60 characters. Not sent when the session was created with a title, or renamed while the answer streamed (D37) |
| `done` | `{"session_id", "answer_id", "generation_time_ms", "model_name", "chunks_used_count", "stopped"}` | Terminal. The answer and its citation scores are persisted; `answer_id` names a `chat_answers` row that `GET /chat/sessions/{id}/messages` will return, nested under its question (D40). `stopped` is true when the user pressed Stop before the text was finished — the text is what had been generated by then. Stop pressed after `answered` ends the run with `stopped: false` and leaves unscored citations unverified. A failure after `answered` still ends in `done`, never `error` |
| `error` | `{"message": "..."}` | Terminal. The run failed, was cancelled by a shutdown, or ended without completing |

#### DELETE /chat/threads/{thread_id}

Stop — the button. The run winds up instead of being killed: whatever had been
generated is persisted, and the thread ends with `done` carrying `stopped: true`, so
a client that reloads keeps the half it read. Cooperative by design, because a
cancelled task cannot save anything; a run that does not honour the signal within
`chat.stop_grace_seconds` is cancelled and its thread ends with `error` instead.

**Response:** `204`, whether or not a run was still going — by the time the button is
clicked the answer may already have landed, which is not an error to report. Stopping
twice is a no-op.

**Exactly one terminal event ends a thread**, always. A client waits for `done` or
`error` and never for a timeout — a run that crashes, is cancelled, or whose producer
simply stops still writes `error`, because a reader with no terminal event has
nothing to tell it to stop waiting.

Between events the server sends SSE comment frames (`: keep-alive`) so idle
connections and the proxies in front of them stay open. `EventSource` never surfaces
them as events.

#### POST /notebooks/{id}/deep-search *(planned — not implemented)*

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

#### POST /notebooks/{id}/deep-search/ingest *(planned — not implemented)*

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

#### GET /notebooks/{id}/chunks

The passage behind a citation. Citations store Qdrant point IDs, not text (D34 — the
text lives in Qdrant under exactly those IDs), so this is the read that turns
`chunks[].chunk_id` from `GET /chat/sessions/{id}/messages`, or `source_chunk_ids`
from a `citation` event, back into what the claim rests on.

Query: `ids` repeated, 1–20 UUIDs (`?ids=…&ids=…`). More or none is `422`.

**Response (200):**

```json
{
  "items": [
    {
      "chunk_id": "uuid",
      "source_id": "uuid",
      "source_type": "pdf",
      "chunk_index": 12,
      "text": "HNSW builds a layered proximity graph…",
      "section_path": ["Vector databases", "Indexing"],
      "page_number": 4,
      "url": null
    }
  ]
}
```

Items come back in the order asked for. An ID with no point is **absent**, not an
error: its source was deleted, or re-ingested into fewer chunks (D32) — the citation
outlives its passage, and the client shows the claim alone. Note the converse too: a
re-ingest that produces the same `chunk_index` overwrites the point in place (D4), so
an old citation reads the *current* text at that index.

Scoping follows D29: `VectorStore.get_chunks` is a `scroll` whose filter carries the
notebook condition and a `HasIdCondition` together, never `retrieve(ids)` followed by
a check in Python. An ID from another notebook therefore reads nothing — the same
empty answer as an ID that never existed — and a notebook with no collection yet
returns `{"items": []}`. No vectors and no `char_start`/`char_end` are returned; they
serve retrieval and evaluation, not a reader.

**Errors:** `401`, `404 NOTEBOOK_NOT_FOUND`, `422` (no `ids`, more than 20, or not UUIDs).

#### GET /notebooks/{id}/usage

Aggregates the `llm_calls` ledger (§4.1) for one notebook. Query params: `since`
(inclusive) and `until` (exclusive), ISO 8601; a timestamp without an offset is read as
UTC. Only a bound the caller sends filters rows; an omitted one is echoed in `window`
as the notebook's creation or now. `since >= until` is `422 USAGE_INVALID_WINDOW`.

**Response (200):**

```json
{
  "notebook_id": "uuid",
  "window": {"since": "2026-08-01T00:00:00Z", "until": "2026-08-17T00:00:00Z"},
  "totals": {"calls": 128, "input_tokens": 491800, "output_tokens": 50500, "cost_usd": "0.412300", "unpriced_calls": 0},
  "by_operation": [
    {"operation": "generate",       "calls": 62, "input_tokens": 388400, "output_tokens": 41200, "cost_usd": "0.331900", "unpriced_calls": 0},
    {"operation": "condense_query", "calls": 62, "input_tokens":  12400, "output_tokens":  3100, "cost_usd": "0.004700", "unpriced_calls": 0}
  ],
  "by_session": [
    {"session_id": "uuid", "title": "Benchmarks", "calls": 40, "input_tokens": 150000, "output_tokens": 16000, "cost_usd": "0.130000", "unpriced_calls": 0},
    {"session_id": null,   "title": null,         "calls":  6, "input_tokens":  20000, "output_tokens":  2000, "cost_usd": "0.017000", "unpriced_calls": 0}
  ]
}
```

Every list is sorted most expensive first. `by_session` groups on `llm_calls.session_id`;
the `null` entry gathers chats since deleted (the key is ON DELETE SET NULL) and calls
made outside a chat.

`cost_usd` is serialized as a string, not a number — JSON floats cannot represent decimal currency exactly, and the column is `NUMERIC` for the same reason. `unpriced_calls` counts rows whose model was missing from the price table; when it is non-zero, `cost_usd` is a lower bound and the response is honest about that rather than quietly under-reporting.

#### GET /me/usage

The caller's own spend: every ledger row whose `user_id` is theirs, scoped by
`api.auth.visible_llm_calls` — by the row's owner, not through its notebook, because
spend outlives the notebook. Same query params, `window` (the default `since` is the
account's creation) and serialization as above.

```json
{
  "window": {"since": "...", "until": "..."},
  "totals": {"calls": 300, "input_tokens": 1200000, "output_tokens": 110000, "cost_usd": "1.020000", "unpriced_calls": 0},
  "by_notebook": [
    {"notebook_id": "uuid", "name": "Vector databases", "calls": 128, "cost_usd": "0.412300", "input_tokens": 491800, "output_tokens": 50500, "unpriced_calls": 0},
    {"notebook_id": null,   "name": null,               "calls":  20, "cost_usd": "0.050000", "input_tokens":  60000, "output_tokens":  5000, "unpriced_calls": 0}
  ],
  "by_operation": [{"operation": "generate", "calls": 150, "input_tokens": 900000, "output_tokens": 90000, "cost_usd": "0.800000", "unpriced_calls": 0}]
}
```

The `null` notebook gathers every notebook since deleted, in one bucket: once the key
is nulled there is nothing left to tell them apart.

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
  "totals": {"calls": 4182, "input_tokens": 9120400, "output_tokens": 611020,
             "cost_usd": "14.882100", "unpriced_calls": 12},
  "groups": [
    {"key": "uuid", "label": "thao@example.com", "calls": 3011, "input_tokens": 6810000,
     "output_tokens": 450200, "cost_usd": "11.204400", "unpriced_calls": 0},
    {"key": null,   "label": null, "calls": 388, "input_tokens": 790100,
     "output_tokens": 40100, "cost_usd": "1.093200", "unpriced_calls": 12}
  ]
}
```

`key` is the user id, the model name or the operation, as `group_by` says; `label` is the
account's email under `group_by=user` and `null` otherwise. An omitted `since` is labelled
with the first account's `created_at`.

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
        # Mapped, never passed as ORM rows (constraint 5); a follow-up is condensed from it.
        history=[ChatTurn(role=turn.role, content=turn.content) for turn in history],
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

`docker/docker-compose-dev.yaml`, driven by `make up` / `make down`. Every port and credential is read from `src/.env` with a default, so the containers and `Settings` read one file.

| Service | Image | Ports | Notes |
|---|---|---|---|
| `postgres` | `postgres:17-alpine` | 5432 | Healthcheck `pg_isready` |
| `redis` | `redis:7-alpine` | 6379 | `--appendonly yes` — the ARQ queue and the chat thread streams (D35) |
| `qdrant` | `qdrant/qdrant:v1.12.4` | 6333 (REST + `/dashboard`), 6334 (gRPC) | `nofile` ulimit raised: one collection per notebook per embedding (D38) opens many files |
| `minio` | `minio/minio` | 9000 (S3), 9001 (console) | |
| `phoenix` | `arizephoenix/phoenix:version-19.21.0` | 6006 (UI + OTLP HTTP), 4317 (gRPC) | Tracing collector (D36); the app exports to it only when `WORKBOOKLM_TRACING__ENABLED=true` |
| `worker` | built from `docker/worker.Dockerfile` | — | The ARQ ingestion worker, with hosts overridden to the compose service names. `make worker` runs the same thing on the host |

There is **no `api` container and no Ollama container**: `make api` runs uvicorn on the host with reload, and Ollama (when it is the embedding or LLM provider) is expected on the host at `localhost:11434`. The web client runs with `make web`. Packaging the API and the web client for production is Phase 7 work.

Phase 8 adds `neo4j:5-community` (7474 browser, 7687 Bolt, `apoc` + `graph-data-science` plugins). Neither the API nor the worker becomes hard-dependent on it at runtime — `/health` reports Neo4j separately and a graph outage degrades to vector-only retrieval rather than failing the service.

### 7.2 Configuration (`src/config.py`)

One `BaseSettings` class composed of nested `BaseModel` groups, so a knob is named after the thing it configures (`settings.storage.bucket`, not `settings.storage_bucket`) and a new dependency adds a group instead of a prefix convention nobody enforces.

```python
class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", ".env.local"),
        env_file_encoding="utf-8",
        env_nested_delimiter="__",     # WORKBOOKLM_DATABASE__HOST -> database.host
        env_prefix="WORKBOOKLM_",
        extra="ignore",
        frozen=True,                   # read once at boot, never mutated afterwards
    )

    environment: Literal["dev", "test", "prod"] = "dev"
    debug: bool = False
    api_host: str = "0.0.0.0"
    api_port: int = 8000

    database:  DatabaseSettings   # host/port/user/password/name/driver/pool_size/echo + .dsn
    qdrant:    QdrantSettings     # host/port/grpc_port/use_tls/api_key/collection_prefix + .url
    queue:     QueueSettings      # Redis host/port/db/password, max_tries,
                                  # retry_delay_seconds, job_timeout_seconds + .dsn
    embedding: EmbeddingSettings  # provider (ollama|openai|cloudflare) + one credential block
                                  # per provider; blank model/dimensions resolve from tables (D38)
    sparse_embedding: SparseEmbeddingSettings   # local BM25 for the sparse leg
    llm:       LLMSettings        # provider (openai|ollama; gemini declared, not built)/base_url/
                                  # model/api_key/temperature/max_tokens
    inference: InferenceSettings  # mirrors RetrievalConfig + GenerationConfig: condense, rewrite,
                                  # dense/sparse/fusion/rerank knobs, max_context_tokens,
                                  # history_turns, verify_citations, verification_threshold
    chat:      ChatSettings       # thread_ttl_seconds, shutdown_grace_seconds, stop_grace_seconds (D35),
                                  # engine ("rag" | "agent", D47; not read by api/app.py yet)
    agent:     AgentSettings      # D47: max_searches, recursion_limit, context_token_budget
    storage:   StorageSettings    # endpoint/access_key/secret_key/bucket/region/presign_expires
    auth:      AuthSettings       # enabled/provider/firebase_*/bootstrap_admin_emails/...
    ingestion: IngestionSettings  # below
    logging:   LoggingSettings    # level/format/library_levels
    tracing:   TracingSettings    # enabled/endpoint/project_name/api_key (D36, D39)
```

A `dsn`/`url` is a computed property on the group that owns the parts, never a string in `.env`. One password with a `@` in it is all it takes for a hand-assembled DSN to become an afternoon; `quote_plus` in one property is the fix, applied everywhere by construction.

**Ingestion group** (`WORKBOOKLM_INGESTION__*`):

| Setting | Default | Notes |
|---|---|---|
| `max_file_size_mb` | 50 | Configured in MB because that is the unit an operator thinks in; compared in bytes through the `max_file_size_bytes` property, because that is the unit a request arrives in |
| `max_sources_per_notebook` | 50 | |
| `allowed_source_types` | `["pdf", "text"]` | Narrows what the code already supports; it cannot widen it. `"web"` is absent by construction — it is produced by URL submission, never by an upload |
| `fetch_method` | `"manual"` | Default retrieval method: `manual` \| `crawl4ai` \| `jina` (§5.1). A per-call argument overrides it |
| `jina_api_key` | `None` | Blank means the anonymous tier and its rate limit. The reader URL is a constant in `web_loader.py`, not a setting |
| `fetch_timeout_seconds` | 15 | Total budget for one page fetch. `crawl4ai` needs a larger one than `manual` — a browser render is seconds, not milliseconds |
| `max_fetch_size_mb` | 10 | Response body cap for a web source |
| `max_fetch_redirects` | 5 | |
| `chunk_size` / `chunk_overlap` / `min_chunk_size` | 512 / 64 / 50 | Tokens, counted with `tokenizer` (`cl100k_base`); mapped onto `ChunkConfig` by the worker |

The formats themselves — and the map from a filename to a `SourceType` — live beside the enum in `models/source.py`, not here: accepting an extension is only meaningful if a loader exists to read it, and that is a fact about the code rather than a knob for an operator.

**Agent group** (`WORKBOOKLM_AGENT__*`, D47, §5.7). Read only when `chat.engine = "agent"`:

| Setting | Default | Notes |
|---|---|---|
| `max_searches` | 3 | `search_notebook` calls per answer, counted by the tool. Past it, the tool tells the model to answer with what it has. With no sources found, the forcing middleware answers `NO_CONTEXT_ANSWER` instead |
| `recursion_limit` | 25 | LangGraph steps per run. A safety net, not a budget: tripping it is an `error` event |
| `context_token_budget` | 6000 | Tokens of search results one run may put in context, counted with `inference.tokenizer` (`cl100k_base`). Each result stays in context for every later turn, so this caps the growth |

**Two rules that are enforced, not merely documented:**

- **No environment variable is read outside this module.** `Settings` is the single reader and handlers receive it as `SettingsDep`. Calling `get_settings()` inside a handler reaches the `lru_cache`d global, which is *not* the instance `create_app()` was handed — in tests the two disagree, and the clients lifespan opened would be configured from one while the handler read the other.
- **Refused at startup, not at runtime:** `auth.enabled = False` or `auth.provider = "dev"` while `environment = "prod"`, and `provider = "firebase"` with no `firebase_project_id` (`aud` and `iss` are both verified against it, so without one every request would 401 at runtime instead of failing here, once, in front of whoever deployed it).
---

## 8. Cross-Cutting Concerns

### 8.1 Error Handling Strategy

Errors are categorized into three tiers:

| Tier | Example | Handling |
|---|---|---|
| **User error** (4xx) | File too large, invalid notebook_id, unsupported format | Return structured error response with actionable message |
| **Transient infra** (retryable) | Ollama timeout, Qdrant connection reset, LLM rate limit | Retry with exponential backoff (worker: automatic via ARQ; API: manual retry) |
| **Fatal** (5xx) | Corrupted PDF, unrecoverable parse error | Log full traceback, mark source as "failed" with error_message, surface to user |

Every 4xx carries a code from `api/errors.py`, because clients branch on it — `AUTH_TOKEN_EXPIRED` means refresh and retry, `AUTH_INVALID_TOKEN` means sign out. Adding a case means adding a constant, never reusing a near-match: URL submission introduces **`SOURCE_INVALID_URL`** (422) rather than borrowing `SOURCE_UNSUPPORTED_TYPE`, which is the answer to "this extension has no loader" and would send a client looking at a file picker.

**rag/ layer exceptions** (never raise HTTP exceptions):

```python
class RAGError(Exception): ...
class LoaderError(RAGError): ...         # Parse failures — and, for WebLoader.fetch,
                                         # everything that stops a page from being read:
                                         # DNS, timeout, non-2xx, wrong content type,
                                         # oversize body, a blocked private address.
                                         # The worker maps them all to status = failed;
                                         # a fetch error is not a different kind of
                                         # "this source cannot be loaded".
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

`GraphError` is treated differently from its siblings on the **read** path: `GraphStoreError` during retrieval is caught inside the pipeline, logged, and swallowed — the query proceeds on vector candidates alone. On the **write** path (graph worker) it behaves like any other job failure: retry with backoff, then mark `sources.graph_status = failed` while leaving `sources.status = processed` untouched, since search still works.

The API layer catches `RAGError` subtypes and maps them to appropriate HTTP responses. The worker layer catches them and updates PostgreSQL job/source records.

### 8.2 Logging & Observability

| Concern | Tool | Notes |
|---|---|---|
| Structured logging | `structlog` | JSON output in production, pretty-print in dev. Every log line includes `notebook_id`, `source_id`, `job_id` where applicable. |
| Ingestion metrics | Custom timing decorators | Log `load_ms`, `chunk_ms`, `embed_ms`, `upsert_ms` per source for bottleneck identification. |
| Retrieval metrics | Custom timing decorators | Log `condense_ms`, `rewrite_ms`, `search_ms`, `generate_ms` per query. |
| LLM cost | `LLMClient` wrapper + `llm_calls` table | One `llm.call` log line and one ledger row per provider call: operation, model, token counts, `cost_usd`, `latency_ms`. See §8.3. |
| LLM tracing | Arize Phoenix (OTLP) + OpenInference | Off unless `tracing.enabled`. One trace per unit of work — `chat.answer` (ChatRunner) and `ingest.source` (the worker) — with a child span per LangChain call carrying the prompt, the completion and the token counts. Log lines inside a span are stamped with `trace_id`/`span_id`, which is what joins a line to the prompt that produced it. See D36. |
| Health checks | `/live` + `/health` | Liveness (the process answers) vs. dependency health (Postgres, Qdrant, object storage each reported by name; 503 if any is down). Redis joins once `services/queue.py` has a client. |
| Graph metrics *(Phase 8)* | Custom timing decorators | Per source: `extract_ms`, `resolve_ms`, `graph_upsert_ms`, `community_ms`, `entities_extracted`, `relations_extracted`, `entities_merged`. Per query: `graph_traverse_ms`, `anchor_entities`, `subgraph_size`. Extraction token counts are logged explicitly — it is the one component whose cost scales with corpus size. |
| Graph readiness *(Phase 8)* | `/health` reports Neo4j as a **non-blocking** dependency | Neo4j down → `{"neo4j": "degraded"}` with an overall 200, because vector retrieval still works. Only PostgreSQL, Qdrant, and Redis can produce a 503. |

### 8.3 Cost Accounting

Every call to a chat model — and, since D42, every embedding call — is recorded: what it cost, how long it took, and which step of the pipeline caused it. Without this, "the LLM bill is too high" cannot be answered with anything better than a guess about which operation is responsible, and the cost budget in `evaluation.md` §10 stays an estimate forever.

**One door.** All LLM invocation goes through a single wrapper, `LLMClient` in `src/services/llm/`. Nothing else in the codebase touches a provider SDK or a LangChain chat model directly. That constraint is what makes coverage structural rather than a rule someone has to remember at each new call site — a component that forgets to report usage cannot exist, because it has no way to reach a model without the wrapper.

**Why `services/`, and why `rag/` imports it directly (D27).** The wrapper is reused outside the engine — summary routes, admin tooling, the eval judge — so it lives in `src/services/llm/`, and `QueryRewriter`, `GenerationService` and `Summarizer` import that same `LLMClient` instead of declaring an interface of their own. This makes `services/llm/` the single named exception to §3.1, and the exception is safe only while the package stays a leaf: no FastAPI, no SQLAlchemy, no import from `api/`, `workers/`, `models/` or other `services/` modules, and no `get_settings()` call. Whatever it imports, `rag/` and `eval/` import too. Tests still substitute freely: each consumer receives the client through its constructor, so a test passes any object with an `ainvoke` method.

```python
# services/llm/schemas.py
class LLMUsage(BaseModel):
    operation: Literal[
        "condense_query", "query_rewrite", "hyde", "generate", "summarize", "title",
        "suggest_followups", "suggest_starters",
        "deep_search", "graph_extract", "judge",
        "embed_query", "embed_verify", "embed_documents",
        "agent_step", "agent_subagent",          # planned, D47
    ]
    notebook_id: UUID | None            # From the client that made the call; None for eval/CLI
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
# services/llm/ — the one wrapper
class LLMClient:
    def __init__(
        self,
        model: BaseChatModel,
        provider: str,
        model_name: str,
        sink: UsageSink | None = None,      # None → usage is logged but not collected
        notebook_id: UUID | None = None,    # Stamped on every LLMUsage and llm.call line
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

**Pricing is code, not configuration.** `services/llm/pricing.py` holds a literal table in USD per 1M tokens, stamped with a version date:

```python
PRICING_VERSION = "2026-08-01"

PRICING: dict[str, ModelPrice] = {
    "gpt-4o-mini":       ModelPrice(input=0.15, cached_input=0.075, output=0.60),
    "claude-sonnet-4-5": ModelPrice(input=3.00, cached_input=0.30,  output=15.00),
    "llama3.1:8b":       ModelPrice(input=0.0,  cached_input=0.0,   output=0.0),   # local
}
```

Prices in `.env` would drift silently between environments and could not be unit-tested; in code they are reviewed, diffed, and pinned by `pricing_version` to the rows they produced, so a price change does not retroactively rewrite history. An unknown model produces `cost_usd = None` plus a warning log — token counts are still recorded, and the gap surfaces as `unpriced_calls` in the usage report instead of hiding behind a confidently wrong number. Local models are priced at zero explicitly, which is a different fact from "unknown" and is stored as one.

**Attribution known up front travels on the record.** The entry point builds one `LLMClient` per request or job, and by then it already knows the notebook, so `notebook_id` is a constructor argument that `_emit` stamps on every `LLMUsage` and every `llm.call` log line. A record is therefore self-describing wherever it ends up — a log search, a sink shared by a multi-step agent — instead of being attributable only while it sits in the sink its request created. It goes on the constructor, not on `ainvoke`, so nothing inside `rag/` has to thread an id through calls it has no other use for. Linkage that exists only later — `answer_id` is created when the answer is persisted, after the calls — is still added by the caller at write time.

**Persistence belongs to the caller.** `rag/` may not import `sqlalchemy` (§3.1), so it never writes the ledger — it only produces `LLMUsage` objects and hands them to whatever sink the caller supplied. Each entry point owns the write:

| Caller | When it persists | Ledger linkage |
|---|---|---|
| `POST /notebooks/{id}/chat` | Once the answer is committed and before `done` is sent, in a transaction of its own — usage metadata only arrives on the provider's final chunk. Every call of the run lands in one `ListUsageSink` on `AnswerRun.usage`: condense, rewrite/HyDE, generate, and the session `title` (D37). `suggest_followups` (D45) is billed by `POST /chat/answers/{id}/suggestions` to the same answer. With the agent engine (D47, planned), `agent_step` / `agent_subagent` replace condense, rewrite and generate. A run that fails writes the calls it made with no answer, since they were billed | `notebook_id` + `user_id` + `session_id` + `answer_id` (null when the run failed) |
| `POST /notebooks/{id}/summary` | On stream close | `notebook_id` |
| Ingestion / graph worker | Once per attempt, after the attempt's outcome is committed — completed, retried or dead alike — in a transaction of its own. The ingest's embedding is one `embed_documents` row (D42) | `notebook_id` + `job_id` + `user_id` (the notebook's owner) |
| `eval/`, `scripts/` | Never — neither may touch the database (§3.1). The eval harness aggregates usage into its run result file instead (`evaluation.md` §8.2) | — |

Rows are batch-inserted once per request or job rather than one at a time, so a five-call query costs one round trip (`LlmCallRepository.add_many` in `repo/llm_calls.py`). The write is deliberately *not* in the answer's transaction: a ledger insert that fails is logged as `llm_calls.write_failed` and costs one batch of rows, never an answer the user has already read. Streaming is the subtle case: a client that disconnects mid-stream still produced a call the provider will bill, so the wrapper records it with whatever token counts were reported before the disconnect.

**Embeddings (D42).** Embedding calls reach the ledger through `MeteredEmbeddingService` (`services/llm/embeddings.py`), the second wrapper of the same shape this section anticipated: it times, prices, logs (`llm.call`) and records one `LLMUsage` per `aembed`/`abatch_embed`, failed and cancelled calls included, with `output_tokens` always 0. It is not a sink argument on `EmbeddingService`, because that service is built once per process and shared by every concurrent answer and job; the entry point instead wraps it per answer (`embed_query`, `embed_verify` in `RagAnswerEngine`) and per ingest attempt (`embed_documents`, passed to `IngestionService.ingest`). One row per call, not per chunk: an ingest is one row however many provider requests the embedder split it into, which answers the old objection that a ledger row per chunk would be a large amount of writing to record zeros. No provider hands a token count back through this path, so input tokens are counted locally with `cl100k_base` — exact for OpenAI's text-embedding-3 family, an estimate for bge-m3 and qwen3.

**Agent harnesses (D47, planned).** `create_agent` must hold a `BaseChatModel`, since the harness makes its own calls, so for the agent engine "one door" cannot mean "one wrapper". It means one sink and one pricing function. `UsageCallbackHandler` (`services/llm/callbacks.py`) is attached to the agent run's config and records one `LLMUsage` per chat-model run (`agent_step`, or `agent_subagent` inside a subagent), cancelled runs included. It uses the same pricing and emit code that `LLMClient._emit` uses, factored into one function so the two cannot drift. A callback rather than an agent middleware: LangChain propagates run-config callbacks into every nested runnable, subagent graphs included, while a middleware covers only the stack it was added to. The handler imports `langchain_core` only, so `services/llm/` stays a leaf.

**Deliberately out of scope for now.** Reranking is not tracked; when a hosted reranker exists it becomes one more `operation` value and one more wrapper. Prompt and completion text are never written to the ledger or to the log line.

### 8.4 Testing Strategy

```
tests/
├── unit/                              # Fast, no external dependencies
│   ├── rag/
│   │   ├── test_chunkers.py           # Deterministic: input text → expected chunks
│   │   ├── test_loaders.py            # Mock file I/O, verify structural extraction
│   │   ├── test_query_condenser.py    # Token-budget trimming; mock LLM, verify fallback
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
│   ├── test_graph_build_e2e.py        # ◇ P8: processed source → graph job → nodes+edges in Neo4j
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
| File upload validation | Extension check + size limit (`ingestion.max_file_size_mb`, 50MB) + per-notebook source cap. The client's `Content-Type` is ignored | Add virus scanning (ClamAV), content sniffing that agrees with the extension |
| Server-side request forgery | `POST /notebooks/{id}/add-url` is the one place a user makes the server fetch an address they chose. The API accepts only `http`/`https`; the fetch itself (`WebLoader.fetch`, §5.1) refuses loopback, link-local, private and reserved addresses, **re-checked on every redirect hop**, caps the body while streaming, and caps redirect count. It runs in the worker, not the API process | Egress allowlist or an outbound proxy if URL ingestion is ever opened to untrusted users |
| Third-party page readers | `fetch_method = "jina"` sends the submitted URL to `r.jina.ai` and the page content comes back through it. That is data egress to a party who is not in any other part of this system, so it is a per-deployment choice with a default of `manual`, and it is recorded per source in `metadata_json.fetch_method` | Keep it off for anything private. If it is on, say so where users add sources — the URL they paste leaves the deployment |
| Headless browser | `fetch_method = "crawl4ai"` runs Chromium on untrusted pages inside the worker: a renderer, a JS engine and whatever the page chooses to execute. The address blocklist also stops protecting on its own here, since script inside the page issues its own requests | Run the browser in its own container with no network route to internal services, not beside the worker |
| Prompt injection through sources *(agent engine, D47 — planned)* | Source text reaches a model that can call tools. What it can make the agent do is bounded by the tools: the only project tool is read-only `search_notebook`, and its scope is closed over, not an argument (§5.7), so an instruction in a PDF cannot widen a search beyond the caller's notebook. The the agent has no filesystem tools at all, so never a disk or a sandbox | Any tool that writes (notes, summaries, a source) or reaches the network needs its own decision record and a human gate (§8.6) before it is added |
| SQL injection | Prevented by SQLAlchemy ORM | No raw SQL queries anywhere |
| Cypher injection *(Phase 8)* | All Cypher uses parameterized queries (`$notebook_id`, `$entities`); no string interpolation of user input, including entity names | Same rule; additionally never expose a raw-Cypher endpoint to clients |
| Graph data isolation *(Phase 8)* | Every node carries `notebook_id`; every query is scoped by it, and the notebook is ownership-checked before the query runs (D18) | Unchanged — `user_id` scoping in Cypher would duplicate a check already made upstream |
| CORS | No `CORSMiddleware` at all — the web client is same-origin through its proxy (D43) | Add it, locked to the frontend origin, only if a browser ever calls the API directly |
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
User uploads a PDF in the web sources panel
  │
  ├─ Web: POST /notebooks/{id}/sources (multipart, through the proxy)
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
  │   ├─ Enqueue job → ARQ/Redis
  │   └─ Return 202 { source_id, status: "pending" }
  │
  ├─ Web: polls GET /notebooks/{id}/sources/status every 2s while in_progress
  │
  ├─ ARQ Worker picks up job:
  │   ├─ UPDATE source status → "processing"
  │   ├─ Download file from MinIO to /tmp
  │   ├─ Call IngestionService.ingest(file_path, metadata):
  │   │   ├─ PdfLoader.load() → LoadedDocument
  │   │   ├─ StructuralChunker.chunk() → Chunk[]
  │   │   ├─ EmbeddingService.embed_batch() → vectors
  │   │   └─ QdrantVectorStore.upsert() → done
  │   ├─ UPDATE source status → "processed", chunk_count = N
  │   └─ Clean up temp file
  │
  └─ Web: poll sees status "processed", updates the sources panel
```

**A URL source (`POST /notebooks/{id}/add-url`) differs in exactly four places.** The route validates and normalizes the URL instead of a file, hashes that string instead of bytes, and writes the row with `file_size_bytes = 0` and a `storage_key` that has no object behind it yet. The worker then does the write the upload path did before the commit: `WebLoader.fetch(url, method)` → `storage.put(storage_key, page.content)` → update `storage_key`, `file_size_bytes` and `metadata_json` → parse the archived file. Everything from `IngestionService.ingest()` onward — chunking, embedding, upsert, status, polling — is byte-for-byte the same code path.

### 9.2 Question & Answer (Read Path)

```
User types a question in the web chat panel
  │
  ├─ Web: POST /notebooks/{id}/chat {message, session_id?, source_ids?}  (via the Next.js proxy, D43)
  │
  ├─ FastAPI route handler (api/routes/chat.py):
  │   ├─ owned_notebook → 404 if not the caller's; session must belong to this notebook
  │   ├─ Insert the question (chat_messages, parent_answer_id = session.active_answer_id)
  │   ├─ AnswerJob(...) → ChatRunner.start(thread_id, job)
  │   └─ 202 {thread_id, session_id}   ← the request ends here (D35)
  │
  ├─ ChatRunner._run (asyncio task in the API process, span "chat.answer", trace_session):
  │   └─ each event the producer yields → XADD to the thread's Redis Stream
  │
  ├─ AnswerJob (services/chat_answers.py) around RagAnswerEngine (services/rag_answers.py):
  │   ├─ ChatRepository.conversation → branch_to(parent) → answered turns only → list[ChatTurn]
  │   ├─ One ListUsageSink + MeteredEmbeddingService for this answer (D42)
  │   ├─ RetrievalPipeline.aretrieve(question, history, source_ids):
  │   │   ├─ QueryCondenser → standalone question (skipped without history)
  │   │   ├─ QueryRewriter → [hypothetical_doc] | [q1, q2, q3] | [question]
  │   │   ├─ VectorStore hybrid search per query: dense + sparse, RRF, notebook filter on every leg
  │   │   ├─ Reranker (rerank_strategy = "none" today — no implementation yet)
  │   │   └─ RetrievalResult
  │   ├─ Titler task started alongside (first question of an untitled session, D37)
  │   ├─ GenerationService: one streamed call → "token" events → [n] markers → "citation" events (pending)
  │   ├─ Persist chat_answers + chat_citations, move active_answer_id → "answered" (+ "title")
  │   ├─ CitationVerifier scores each claim → scored "citation", scores written
  │   ├─ Insert sink.records into llm_calls (session_id, answer_id) in their own transaction (§8.3)
  │   └─ "done" {answer_id, generation_time_ms, model_name, chunks_used_count, stopped}
  │
  └─ Web: GET /chat/threads/{thread_id}/events (SSE, Last-Event-ID to resume)
          renders tokens as they arrive, citation chips on "citation", scores on its scored copy
```

**With `chat.engine = "agent"` (D47, partly built).** Only the box around retrieval and generation changes. Everything before it and after the last `citation` is the same:

```
  ├─ AnswerJob around AgentAnswerEngine (services/agent_answers.py):
  │   ├─ ChatRepository.conversation → list[ChatTurn] (no LangGraph checkpointer — the tree stays in Postgres)
  │   ├─ One ListUsageSink, MeteredEmbeddingService, a scoped search, CitationNumbering → one AgentContext
  │   ├─ agent.astream(history + question, context=AgentContext), UsageCallbackHandler in config
  │   │   ├─ model turn (tool_choice forced until a source has arrived) → search_notebook(query)
  │   │   │     → runtime.context.search → RetrievalPipeline.aretrieve (no condense, no rewrite; notebook filter bound by the engine)
  │   │   │     → ToolMessage(content for the model, artifact = numbered sources) → "searching" {query}
  │   │   ├─ … more searches, up to agent.max_searches …
  │   │   └─ final main-agent turn → "token" events (none before a source has arrived)
  │   └─ sources collected from the artifacts → rag/generation/citations.py → "citation" events (pending)  ← not built yet
  │   … then persist, "answered", verification, ledger, "done", as above
```

### 9.3 Graph Build (Write Path) *(Phase 8 — planned)*

```
Source reaches status "processed" (end of §9.1)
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
  └─ Web: graph panel becomes available for this notebook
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
| 1 | Add Neo4j to Docker Compose; add config block; add `/health` non-blocking probe | Removing the service |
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
| D5 | LangGraph for retrieval pipeline | Plain async functions, LangChain LCEL | LangGraph gives named nodes and edges (visible in LangGraph Studio), conditional routing (skip rerank if <5 candidates), and state snapshots for debugging. LCEL is less transparent for multi-step flows. **Amended (v1.18): not implemented this way.** `RetrievalPipeline` is plain async code with one helper per stage and every stage a `RetrievalConfig` field; it imports no `langgraph`. Stage switches as config gave eval its one-variable attribution without a graph runtime, and Phoenix tracing (D36, D39) supplies the step-by-step visibility LangGraph Studio was chosen for. Revisit if the pipeline gains real conditional routing (the Phase 8 graph leg is the likely trigger). The retrieval side of this stands after D47: the planned agent engine brings in `langgraph` through Deep Agents, but only under `services/agent_answers.py` and `agents/`. `RetrievalPipeline` stays plain async and becomes the body of one agent tool. |
| D6 | Embedding similarity as default verification | LLM-as-judge only, skip verification | Fast enough for real-time (~50ms), zero cost, catches obvious hallucinations. LLM-as-judge is reserved for eval pipeline where accuracy matters more than latency. |
| D7 | Per-notebook Qdrant collections | Single collection with payload filters | Stronger data isolation, simpler deletion (drop collection), no filter overhead on every search. Trade-off: more collections to manage, but at portfolio scale (≤20 notebooks) this is irrelevant. *Amended by D29 (every search also filters on `notebook_id`, so "no filter overhead" no longer holds) and D38 (one collection per notebook **per embedding**).* |
| D8 | SSE over WebSockets for streaming (the transport; what it streams is decoupled from the request by D35) | WebSocket, long polling | SSE is simpler for unidirectional server→client streaming (which is all we need for LLM tokens). Native browser support via EventSource. WebSockets would be needed if we added collaborative features. |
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
| D22 | URL submission gets its own endpoint, `POST /notebooks/{id}/add-url` | One `POST /sources` branching on Content-Type (the original design); a `?type=url` flag on the same path | FastAPI derives the body parser from the handler signature — `file: UploadFile` *is* multipart. Serving JSON from the same path means reading the raw `Request` and dispatching by hand, which erases the generated OpenAPI schema for both halves and puts two validation paths in one function. The two endpoints share one service function, which is also what UC-2's bulk ingest calls, so the duplication is a route decorator and nothing else. |
| D23 | A web source's `content_hash` is the SHA-256 of its **normalized URL**; duplicate *content* is accepted | Hash the fetched bytes (fetch inline at submit); insert first and re-hash after the fetch; no dedup at all for web sources | Deduplication has to answer at submit time, and the only thing the request carries is the URL. Hashing bytes means fetching inside the request — slow, third-party, and an SSRF surface in the API process. Re-hashing after the fetch means the worker discovers a unique-constraint violation on a row the user was already told was accepted, and then has to invent a status for it. So the accepted cost is named rather than hidden: the same article under two URLs, or a page that also exists as an uploaded PDF, is ingested twice and will be cited twice. In exchange, "I already added this link" — the duplicate a user actually means — is caught before anything is fetched. The fetched bytes are still hashed into `metadata_json.content_sha256`, so the duplication is at least visible to a later query. |
| D24 | `WebLoader` owns the HTTP fetch (httpx); the worker owns the archive write | The worker fetches and hands the loader a file; the loader takes a URL string and parses lazily | The rules that govern retrieving a page — timeouts, redirect policy, size cap, private-address blocklist, user agent — are properties of reading a web page, and they belong beside the parser that depends on them rather than in the worker, where the next caller (`eval/`, a CLI backfill) would reimplement them slightly differently. httpx under `rag/` breaks nothing: §3.1 forbids `fastapi` and `sqlalchemy`, and the loader still touches no database and no object storage. Keeping `load(file_path, metadata)` unchanged is the other half — the worker archives the bytes first and parses the archive, so a re-ingest reproduces the original page instead of silently substituting whatever the URL serves today. |
| D25 | Web retrieval is a **method** on `WebLoader` — `manual` (httpx), `crawl4ai` (headless browser), `jina` (third-party reader) — with `manual` as the default | One method only (httpx + trafilatura); always render with a browser; a separate `JinaLoader`/`Crawl4AILoader` class per method | The three differ in *how the bytes are obtained*, not in what a loaded document is, so a separate loader class per method would duplicate the URL validation, the address blocklist, the size cap and the archive contract three times, and `_select_loader` would have to branch on something that is not `source_type`. Keeping one loader and one enum also means the choice is recorded per source (`metadata_json.fetch_method`) instead of being implied by which class ran. `manual` is the default because it is the only one with no browser and no third party: `crawl4ai` costs a Chromium process per fetch and gives page JavaScript a renderer inside the worker, and `jina` sends the URL and the page content to someone else. Both are real capabilities for JavaScript-only pages, and both are opt-in for reasons that belong in §8.5 rather than in a default. |
| D26 | Building `ingestion_jobs` now, reversing the original deferral | Keep extending `sources.status`/`sources.error_message`; increment `retry_count` in place on one row per source | The deferral (§4.1) assumed every fact the table would hold already existed in ARQ's `job_try` or on the `sources` row. That stopped holding once the error taxonomy needed per-attempt history: `job_try` only describes the attempt in flight, and `sources.error_message` is overwritten by each retry, so "what the first error was as opposed to the last" was unrecoverable the moment a second attempt ran. One row per *attempt* (not per source) makes `COUNT(*) WHERE source_id=?` the attempt count and `ORDER BY queued_at ASC LIMIT 1` the first error, for free. The duplication the original reasoning warned about is accepted because it is now history, not live state — Redis still owns the attempt in flight. |
| D27 | The LLM wrapper lives in `services/llm/` and `rag/` imports it directly — a named exception to the dependency rule | Keep `LLMClient` in `rag/llm/` (the original §8.3); keep it in `services/llm/` but have `rag/` depend on a protocol it declares | One client shared by every caller, the engine included, means one place for pricing, retries and logging, and no parallel interface to keep in step with a single implementation. Keeping it in `rag/` would make summary routes and admin tooling import the engine just to reach a chat model. The exception costs a discipline on `services/llm/`: it must stay a leaf (no FastAPI, SQLAlchemy, `api/`/`workers/`/`models/`/other `services/` imports, no `get_settings()`), because whatever it imports, `rag/` and `eval/` import too — and an import-linter contract should say so, not a review comment. |
| D28 | Condensing a follow-up is its own pipeline stage (`QueryCondenserProtocol`) that runs before rewrite, reading history trimmed to a `cl100k_base` token budget | Fold history into the HyDE / multi-query prompts; make condensing a mode of the rewriter; condense in the route before calling `rag/`; count tokens with each model's own tokenizer | History inside the rewrite prompts saves one call but leaves two paths broken: `rewrite_strategy = "none"` would still search the literal follow-up, and the reranker would still score it — a HyDE rewrite is a passage, not a question a cross-encoder can use. Making it a rewriter mode would turn `"none"` into "call the LLM when there is history", force the rewriter to return a standalone question beside its rewrites, and blend two stages into one `rewrite_ms` and one ledger operation — the attribution eval exists to make (`evaluation.md` §8.1). Condensing in the route would put eval and the CLIs on a different code path from production. One tokenizer for every provider because the budget guards cost and context, not billing (money comes from `usage_metadata`), and asking a non-OpenAI model to count falls back to a `transformers` GPT-2 tokenizer that is not installed. |
| D29 | Keep per-notebook collections (D7) **and** filter every search on a `notebook_id` payload field, inside Qdrant | Collections alone (D7 as written); one shared collection with the filter as the only boundary; scoping or source selection by filtering results in Python | A collection name is derived from a caller's argument, so D7 isolates only as long as that derivation is right; the filter turns a wrong collection into an empty result instead of a leak, at the cost of a payload field and an index (the "no filter overhead" line in D7 no longer holds, and is accepted). A shared collection would reverse D7's deletion story for no gain at this scale. Filtering in Python is rejected outright: it breaks top-k silently — ask for 10, keep 3 — and a source subset is exactly the case where most candidates belong to other sources. The filter sits on every RRF prefetch as well as the fused query; Qdrant 1.12 propagates the outer filter to prefetches, but relying on that silently is avoidable. `tests/integration/test_notebook_scoping.py` proves each property against a real Qdrant, including a foreign-stamped point planted inside the collection. Cost: points written before the stamp are unreachable until re-ingested. |
| D30 | Tables are handled inside `StructuralChunker`, with `table.py` reduced to a row-splitting helper | `CompositeChunker([StructuralChunker(), TableChunker()])` as §5.1 originally sketched; a TABLE-aware branch in `RecursiveChunker` | The loader already types every block, so the one chunker that walks the document knows a table when it reaches one. A composite of two chunkers over the same document leaves questions with no good answer — which of them owns `chunk_index` (and therefore the point IDs, D4), how their outputs interleave in document order, and whether a table is chunked twice. Caption = `section_path`, repeated with the header on every piece of a split table; guessing a caption paragraph was rejected because a wrong heuristic glues unrelated prose onto every table. |
| D31 | A pdf/web chunk with no governing heading gets `section_path = [document.title]`; `validate_chunk` rejects `[]` for pdf/web | Keep `[]` as "a legitimate fact about a flat document"; prefix the title to every path; root `text` sources too | The AC says `section_path` is populated for every chunk, and a citation that can still name the document beats one that says nothing about where. Measured on real PDFs the unheaded stretch is small (0–3 cover blocks, under 1% of characters, on an arXiv paper, a NIST report and a Vietnamese transcript) — the case that matters is the flat document with no headings at all, where every chunk would otherwise be `[]`. `PdfLoader`'s title falls back to the filename for exactly that case, as the text and web loaders already did. Prefixing every path was rejected as noise that `source_id` already carries; `text` is exempt because its only title is a filename. |
| D32 | Re-ingest trims leftovers **after** the upsert: `delete_source(..., from_index=len(chunks))` deletes the source's points with `chunk_index >= M` | Delete the whole source before upserting; fold `chunker`/`chunk_size` into the point ID; leave orphans for a periodic sweep | D4's point IDs overwrite only the indexes a new run produces, so switching chunkers silently leaves the old tail in Qdrant and search returns both strategies' chunks. Deleting everything first gives the same end state but opens a window where the source has no points at all, and if the embed-then-upsert fails the previous version is gone rather than intact. Changing the ID scheme would break D4's idempotency (enforced constraint 4). The delete reuses `_scope_filter`, so it is notebook-scoped the same way every search is. |
| D33 | A delete writes the external stores **first** and commits the Postgres row **last** — `DELETE /notebooks/{id}` drops the Qdrant collection (D7) and `delete_prefix({notebook_id}/)`, `DELETE /sources/{id}` deletes the source's points through `_scope_filter` (D29) and `delete_prefix({notebook_id}/{source_id}/)`, then the row goes | Commit the row first and clean up after; clean up in a background job; leave it to a periodic sweep | The two failure modes are not symmetric. A row that outlives its blobs is a delete the client can simply repeat — both external deletes are no-ops on a store that holds nothing, so the retry converges — while blobs and points that outlive their row are unreachable: nothing left in Postgres names the collection or the prefix, and no request can ever reach them again. This is the delete-side mirror of the upload order in §4.3 (object first, row second) and is chosen for the same reason: never leave behind the half nobody can see. A background job or a sweep would need its own record of what to delete, which is the row that was just deleted. Cost: a failed external delete surfaces as a 500 on an otherwise valid request, and the notebook stays visible until the client retries. `tests/integration/test_notebook_cascade_e2e.py` and `test_source_cascade_e2e.py` prove the end state against a real Qdrant and MinIO — the first sweeps *every* collection for points stamped with the deleted notebook_id, the second checks the neighbouring source inside the same collection is untouched. |
| D34 | Citations are **rows** — `chat_citations` (one per claim) plus `chat_citation_chunks` (one per supporting chunk, carrying `source_id`) — not a `citations_json` column as §4.1 originally specified | `citations_json` JSONB array of {claim, source_chunk_id, source_id, confidence}; one flat table repeating the claim per chunk; a JSON column plus a generated index | A JSON array serves exactly one access pattern: render the message it belongs to. Every other question about citations — which source is cited most, how often the verifier disagrees, which claims rest on a source since deleted — becomes a full scan with a parse per row, and no index helps. As rows it is a GROUP BY over an indexed column, which is what `GET /notebooks/{id}/chat/cited-sources` is. The flat single table was rejected because a claim stops being an entity with an id: editing or deleting one means matching on its text. `source_id` is a real FK, so ON DELETE SET NULL keeps the transcript honest when a document is removed; `chunk_id` is not, because chunks live in Qdrant. Cost: two extra tables, a two-level `selectinload` on the read path, and citations written in the same flush as their message (an answer whose citations failed to save renders as unsourced, which is worse than an error the caller can retry). `retrieved_chunks_json` stays JSON on purpose — it is the diagnostic snapshot of everything retrieved, read by a human, never queried. |
| D35 | Chat is a **gateway**: `POST /chat` starts a run and returns a `thread_id`; the run writes events to a Redis Stream; `GET /chat/threads/{id}/events` is only a reader, and a disconnect cancels nothing | SSE response *is* the generation (the original design — stream tokens straight out of the POST, cancel the run when the client goes away); Pub/Sub instead of a Stream; a List; run the answer in an ARQ worker | Tying the run to the response means a phone that locks its screen throws away an answer already paid for, and a reconnect has nothing to reconnect *to*. Splitting them makes the failure recoverable: events live in Redis for `chat.thread_ttl_seconds`, and `Last-Event-ID` resumes exactly where the client stopped rendering. Pub/Sub was rejected for having no history — a two-second reconnect loses exactly the two seconds it was meant to recover — and a List for consuming entries, so two tabs on one thread would split the answer between them. An ARQ worker would survive an API restart, but makes chat unavailable whenever the worker is down and adds a hop to the first token; the run is an asyncio task in the API process instead, owned by `ChatRunner`, which holds a strong reference (a task nobody references can be garbage collected mid-run), always ends a thread with a terminal event, and on shutdown drains for `chat.shutdown_grace_seconds` before cancelling. **This supersedes the cancel-on-disconnect behaviour**: a client who asks and walks away still pays for the answer, bounded by the run itself. Stopping is therefore explicit — `DELETE /chat/threads/{id}` — and cooperative: the producer is asked to wind up, persists what it has and sends `done` with `stopped: true`, because `task.cancel()` cannot save the text the user pressed Stop to keep. Forced cancellation remains the fallback for a run that will not honour the signal. |
| D36 | LLM **tracing** is Arize Phoenix over OTLP, instrumented globally at the entry point via OpenInference, with one explicit span per unit of work; off by default | Decorate `rag/` with a tracer; LangSmith; a hand-rolled span per stage; rely on the `llm_calls` ledger and structlog alone | The ledger answers "what did it cost?" and deliberately holds no prompt or completion text (§8.3), and structlog answers "what happened?"; neither can show the prompt a wrong answer came from, or where 9 seconds went across condense → rewrite → search → generate. OpenInference instruments `langchain_core` through a global callback handler, so **`rag/` needs no change at all** — no SDK import, no tracer argument, no decorator — which is exactly what the dependency rule (§3.1) exists to protect, and is why a decorator inside `rag/` was rejected: the first one someone forgot would make `eval/` and production diverge silently. LangSmith was rejected for being hosted-only for the feature set that matters here; self-hosted Phoenix keeps prompts, which are user documents, on the same machine as the rest of the data (§8.5). The explicit `chat.answer` / `ingest.source` spans exist because instrumentation alone yields four unrelated traces per answer with nothing saying they were one question — OpenTelemetry parents a span to whatever is current, so one block at the entry point groups them and stamps every log line in between. Off by default because an exporter retrying against a collector nobody is running is a cost with no benefit; `make up` starts one, and `WORKBOOKLM_TRACING__ENABLED=true` is the whole switch. Endpoint and key are passed as arguments, never read by `phoenix.otel` from its own environment variables, because `Settings` is the single reader of the environment (enforced constraint 2) and a second channel would be invisible to it. Cost: ~14 transitive OpenTelemetry packages, and the collector's own container. |
| D37 | A session is **titled by one LLM call made alongside its first answer**, persisted before `done` and announced by a `title` SSE event on that thread; the fallback is the question cut to 60 characters | Generate the title inside `POST /chat` and return it in the 202; title from the question alone with no model; title after the answer from question + answer; let the client name sessions | The answer is what the user is waiting for, so nothing may delay its first token — generating in the POST would put a whole model round-trip in front of the stream. Started as a concurrent task when the run starts, a six-word title is finished long before the last token, so waiting for it after the answer costs nothing in practice, and a 10 s cap (`TITLE_WAIT_SECONDS`) keeps a slow provider from holding back `done`. Titling from question + answer would name the session better for vague questions but serialises the call after generation, which is exactly the latency this avoids. The event rather than a field on `done` because `done` describes a message and a title describes a session; a client that ignores it still sees the title on its next session-list fetch. Titled once, by the first question that gets an answer, and only into an empty `title`: a session created with a title, or renamed while the answer streamed, keeps the user's name, and clearing a title with PATCH is respected on later questions because by then the session has an answer. Not "the question at `position == 1`": the title is written in the answer's commit, so a first run that failed would have left the session untitled for good. The titler degrades and never fails the answer — a failed, blank or late call yields the truncated question. The call is ledgered as operation `title` under the answer's notebook. Implemented as `title()` on both engines (`RagAnswerEngine` with the model, `PlaceholderAnswerEngine` by truncation), with the prompt and output cleaning in `rag/generation/titler.py`. |
| D38 | The dense embedder is **switchable by one setting** (`embedding.provider`: `ollama` / `openai` / `cloudflare`), with per-provider credential blocks and a (provider, model) → dimension table; and a notebook has **one Qdrant collection per embedding** — `notebook_<id>__<embedding_fingerprint>` | One shared `base_url`/`api_key` pair swapped on every switch; dimension always set by hand; keep `notebook_<id>` and rely on re-ingest overwriting it; stamp the model in Qdrant collection metadata | Vectors from two embedders are unrelated spaces, and a query vector from one searched against the other raises nothing when the widths match — `qwen3-embedding:0.6b` and bge-m3 are both 1024-d — it returns wrong neighbours. The fingerprint (provider, model, dimension, slug + short hash) in the collection name turns that into an empty collection until re-ingested (`scripts/reembed_cli.py`), and switching back finds the old one intact. Collection metadata was rejected because the pinned server (1.12) predates it. A whole-source delete and a notebook delete reach every embedding's collection (and the untagged legacy one), or a deleted source would return on the next switch back; the re-ingest trim touches only the live one. Workers AI goes through a ~100-line httpx client rather than `langchain-cloudflare` or the OpenAI-compatible endpoint, to own batch size (schema cap 100) and 429 handling; it returns dense vectors only, so the sparse leg stays on local BM25. Cost: collections of the previous embedding are kept until dropped by hand, a switch means a full re-embed, and documents leave the machine when a hosted provider is live. Embedding calls are metered into the usage ledger per answer and per ingest attempt (D42). |
| D39 | **One trace per question, one Phoenix project for the product.** The `chat.answer` root carries the question and the final answer; LLM spans are named after their `operation` (`condense_query`, `hyde`, `generate`, `title`); embeddings and Qdrant calls get spans through `TracedEmbeddingService` / `TracedVectorStore` wrappers handed in by the entry point; API and worker share `<project_name>`, eval keeps `<project_name>-eval`. Amends D36 | Keep `-api`/`-worker` projects (D36 as written); add spans inside `rag/`; instrument httpx/Qdrant globally | Before this, a trace listed with blank input and output, showed three identical `ChatOpenAI` rows, and had an unexplained gap where the query embedding and the search ran — the two steps that decide what the answer can cite. The wrappers keep D36's property that `rag/` imports no tracing: it takes anything with `aembed`/`search`, and the entry point decides that "anything" opens a span. Global httpx instrumentation was rejected because it would also trace every web-loader fetch and Firebase key refresh as noise. One project because an answer and the ingest that produced its chunks answer one question ("why did it cite that?"), and `workbooklm.service` still filters them apart. The test suite now forces `WORKBOOKLM_TRACING__ENABLED=false`: integration tests read the developer's .env, and the first app they built registered a real exporter that shipped every later unit test's fake spans into Phoenix. Cost: ingest batches export only a text count, not the texts; a batch of up to 8 texts (a query set) is exported in full. Each answer also runs inside `trace_session(chat_session.id, user.id)`, which sets OpenInference's `session.id`/`user.id` as context: the instrumentor stamps them on LLM spans, `operation_span` on ours, and Phoenix's Sessions view then lists a chat session's questions in order as one conversation. `user.id` is the internal UUID, never an email. |
| D40 | **A conversation is a tree.** An answer is a `chat_answers` row under its `chat_messages` question; a follow-up question points at the answer it was asked after (`parent_answer_id`); the session holds one pointer, `active_answer_id`, and the transcript is the path from the root to it. `ChatRole` is dropped — a row's role is its table. Retry (`POST /chat/messages/{id}/retry`) inserts `variant_index = max + 1` and reruns the whole pipeline; `PATCH …/active-answer` moves the pointer and descends to that branch's newest tip | `variant_index` + `is_active` flags on a flat `chat_messages`; a `parent_message_id` self-FK on one table; retry only the last turn and hide what followed; reuse the old `retrieved_chunks_json` and rerun generation only | An `is_active` flag per row cannot express *which path* is active: it admits variant 1 of turn 1 active together with a turn 2 that belongs to variant 2's branch, and no database constraint forbids it. One pointer on the session makes that state unrepresentable rather than merely illegal. Separate tables because a question has exactly one text and N answers — forcing both into one table behind `role` is what made branching hard, and it left `stopped` / `model_name` / `retrieved_chunks_json` nullable on rows where they did not apply. Retrying mid-conversation is allowed because the follow-ups after the old answer were built on it; branching keeps them intact under their own variant instead of deleting or silently orphaning them. A retry reruns retrieval because a bad answer is as often bad evidence as bad wording. `chat_citations` and `llm_calls` move from `message_id` to `answer_id`, so each variant keeps its own citations and every retry is its own traceable cost. Cost: the largest migration so far (`chat_answers_and_branching` splits assistant rows out, wires `parent_answer_id`, repoints two FKs), `load_history` walks the tree instead of `ORDER BY position`, `cited-sources` (D34) gains a join, and a downgrade keeps only the active branch. |
| D41 | **An edited question is a sibling, not a rewrite.** `POST /chat/messages/{id}/edit` inserts a new `chat_messages` row with the edited question's `parent_answer_id` and answers it; a question's edits are the questions sharing its parent, numbered by `(created_at, id)` in the transcript's user rows (`variant_index`/`variants`, as answers have), and `PATCH …/active-question` switches between them | Update `content` in place and delete the turns after it; a `variant_index` column on `chat_messages`; reuse `active-answer` with either id | The tree of D40 already expresses an edit — a new question at the same point — so nothing in the schema changes, the old question keeps its answers and follow-ups, and switching back is as lossless as it is for answers. The producer's history is `branch_to(parent_answer_id)`, so an edit is never shown the text it replaces. Numbering by position needs no column because siblings are only ever added; the cost is a tie on SQLite's one-second clock (tests compare by id). Unlike a retry, the pointer moves to the parent **when the edit is made**: `load_history` shows an unanswered question only at the active tip, so leaving the pointer on the old branch would hide the edit from a reload mid-answer and, after a failed run, for good. Only answered siblings — plus the showing question itself — are offered in the switcher, since the pointer can only name an answer. An edit passes no titler: D37 titles a session once, and editing the first question does not rename it. |
| D42 | **Embedding calls are metered by a per-request wrapper**, `MeteredEmbeddingService` in `services/llm/`, recording one `LLMUsage` per call under `embed_query` / `embed_verify` / `embed_documents`; the ingestion worker writes them to `llm_calls` per attempt, billed to the notebook's owner | An optional `UsageSink` on `EmbeddingService`'s constructor (the original TODO); one row per chunk or per provider request; token counts from each model's own tokenizer; keep embeddings out of the ledger until a paid provider is live | `EmbeddingService` is built once per process and shared by every concurrent answer and job, so a sink on it would merge two answers' bills — the per-request recipe `LLMClient` already follows was the only one that keeps them apart, and wrapping structurally (as `TracedEmbeddingService` does) needs no change inside `rag/`. The ingest path gains one optional `embedding_service` argument on `IngestionService.ingest`, mirroring `chunker`, because the service there is also per-process. Row per call keeps an ingest at one row. `cl100k_base` is exact for OpenAI and close enough to price bge-m3/qwen3, where loading each model's tokenizer would cost more than the error it removes. The worker bills the notebook's owner because the account report reads rows by `user_id` and an ingest has no request user. Tracking now rather than later because Workers AI is already a live option. Cost: default embedding models are priced at a provisional $0 until real rates are entered, so the ledger shows embedding volume before it shows embedding money; `eval/` and the CLIs pass no sink and record nothing. |
| D43 | **The web client talks to the API through a Next.js Route Handler proxy** (`web/app/api/[...path]/route.ts`): the browser only ever calls same-origin `/api/...`, and the handler forwards to `WORKBOOKLM_API_URL` with the bearer token and `Last-Event-ID`, passing the response body back as a stream so SSE flows as it arrives | Next.js `rewrites`; enable `CORSMiddleware` in `src/api/app.py` and call the API from the browser directly | Two facts found in the code decided it: the API has no CORS middleware, and the SSE endpoint reads `Authorization: Bearer`, which a native `EventSource` cannot set. A proxy solves both without touching `src/` — the client reads the stream with `fetch`, and a same-origin call needs no CORS policy at all. Rewrites were rejected because they cannot add a header or resolve the download redirect server-side (`x-workbooklm-resolve-redirect`, so a presigned URL opens with auth on). Enabling CORS in the API would make a test client decide production's origin policy. Cost: one extra hop per request, and production CORS for a browser calling the API directly is still an open item (§8.5). |
| D44 | **The User ⇄ Admin switch is a web-side swap between two `dev:` bearer tokens** (`dev:user@local.dev`, `dev:admin@local.dev`); the backend decides the role, and the Admin link appears only when `/me` says `admin`. `PATCH /admin/users/{id}` goes through `api.auth.change_user`, which refuses self-modification and the removal of the last active admin and writes one `admin_actions` row per changed field | An `X-Dev-Role` header honoured by `api/auth.py`; a role toggle stored client-side | A header that changes the caller's role is a backdoor in the one file that holds the whole permission surface (enforced constraint 6), and "dev only" is a promise a config mistake can break. Two real dev tokens exercise the real path — verify, JIT-provision, read `users.role` — so what the switch shows is what the backend enforces; `DevIdentityVerifier` is already refused when `environment=prod`. It only works with `AUTH__ENABLED=true`, `PROVIDER=dev` and the admin email in `BOOTSTRAP_ADMIN_EMAILS`; with auth off every request is the local admin whatever the switch says. The self-modification and last-admin rules live in `change_user` rather than the route so every future caller inherits them. Cost: real sign-in (Firebase JS SDK) is still to build. |
| D45 | **Suggested questions are decoration, generated where their input already is.** Follow-ups: one `suggest_followups` call per answer, started once the text is final so it runs beside citation verification, sent as a `suggestions` event and stored as JSON on `chat_answers`. Starters: one `suggest_starters` call per change to a notebook's set of processed sources, made by the worker (`refresh_starter_questions`, enqueued after each ingest with a debounce and after a source delete), stored on `notebooks` with the SHA-256 of the source ids they came from; `GET /notebooks/{id}/starter-questions` serves them and re-enqueues when the fingerprint is stale | Generate starters on every new session; generate them per source at ingest and mix; generate lazily in the GET; follow-ups from an on-demand endpoint; follow-ups not persisted | Per session costs a model call and a wait on every new chat for questions that only change when the sources do. Per source cannot ask across documents and needs its own table. Generating in the GET puts a model call on a page load, which is what the worker exists to avoid — the GET only *enqueues*, so it is still the safety net for notebooks from before the feature, a lost enqueue or a failed call. The fingerprint makes every enqueue idempotent: a burst of ten ingests enqueues ten deferred jobs and the first one to run does the work; the job id carries the fingerprint, so a client polling a stale notebook queues it once. Follow-ups ride the answer's own stream because they need its text and its passages, both of which are in memory only there (the snapshot stores ids, D34); an endpoint would have to re-read the chunks from Qdrant. Stored per answer so each variant keeps its own and a reload shows them. Both calls degrade to an empty list and never raise, as the titler does (D37). **Amended (v1.25):** follow-ups are generated on request, `POST /chat/answers/{id}/suggestions`, not inside the run. Run beside verification, they still held `done` for up to 15 s — the composer showed "Suggesting follow-ups…" long after the answer was final — and a slow or failed call was lost for good. On request, `done` waits on nothing, a failure is retried by asking again, and a reload reads the stored list. The passages come back from Qdrant by the ids in `retrieved_chunks_json`, because the run no longer holds them. |
| D46 | **The citation verifier reads the cited chunks' vectors back from Qdrant instead of embedding them again.** Every search asks for the dense vector (`with_vectors=["dense"]`) and carries it on `ScoredChunk.dense_vector`; `CitationVerifier` seeds its cache with those vectors keyed by chunk text, so only claims reach the embedder. A vector of the wrong width is ignored and the chunk is embedded as before | Keep re-embedding the chunk; cache chunk embeddings in Redis; fetch vectors with a second `retrieve` call after generation; opt-in flag on `search` | The stored vector *is* the embedding of `chunk.text` by the collection's model — every write path embeds that exact string, and D38 ties a collection to one model — so re-embedding it measured nothing new. Chunks are hundreds of tokens and claims one sentence, so the chunk side was most of every verification request's tokens and payload; Phoenix showed ten such calls in flight slowing each other to ~1 s apiece. A cache would duplicate what Qdrant already holds, and a second read would add a round trip to the path this removes one from. Returning the vector on every search rather than behind a flag keeps one code path for the API, eval and the CLIs; the cost is ~10 KB per returned point, and the field is excluded from dumps so eval result files do not grow. Qdrant normalises vectors under cosine distance, which cosine similarity does not see. |
| D47 | **An agent answer engine, built with Deep Agents, beside the RAG engine rather than replacing it (partly built, see §5.7).** `AgentAnswerEngine` (`services/agent_answers.py`, §5.7) is a second `AnswerEngineProtocol` chosen by `chat.engine`, with `rag` the default. Retrieval is one tool, `search_notebook(query)`, which calls a search the engine has already scoped and passed in the run's runtime context (`ToolRuntime[AgentContext]`, declared as `context_schema`), so the agent is compiled once per engine. The tool returns `(content, artifact)`: numbered passages for the model, and `list[NumberedSource]` for the engine, which builds the answer's source list from the artifacts it sees in the stream. A per-run `CitationNumbering` keeps `[n]` unique across searches. Extraction and verification are shared with `GenerationService` through `rag/generation/citations.py`. Model calls reach the ledger through a run-config `UsageCallbackHandler` (`agent_step` / `agent_subagent`). No token is published before a tool result has carried a source, and `tool_choice` forces a search until one has. StateBackend only, read-only filesystem tools, no todo list, subagents off, no checkpointer | LangChain's `create_agent` (a bare tool loop); LangGraph by hand; replace `RagAnswerEngine` outright; put the agent in `rag/`; give the tool `notebook_id`/`source_ids` arguments; a per-answer tool factory that closes over the scope (the v1.21 design, which also rebuilt the agent per answer); the scope in graph state (`state_schema`), which tools can write; `notebook_id`, `source_ids`, the pipeline and the config as separate context fields, which put the pipeline's and tracing's imports in the tool; an `asyncio.Queue` for the tool's status events, merged with the graph stream; a shared per-run registry as the source list, filled by the tool and read by the engine; per-search local numbering (`[2.3]`) or chunk-id markers, which models copy badly; meter with an agent middleware; a LangGraph checkpointer for history; let the model answer with no search when it judges the question general | The gateway already hides the engine behind a protocol (D35), so an agent is additive: ingestion, retrieval, persistence and routes do not move. Deep Agents over a bare `create_agent` because the same harness later carries deep search (planning, subagents, eviction of long tool results into per-run state), and everything that is wrong for chat can be turned off. The price is a `langgraph` dependency, which D5 avoided for retrieval; it is confined to `services/agent_answers.py` and `agents/` and never reaches `rag/` or the `services/llm/` leaf. The agent is not in `rag/` because it needs the ledger sink, tracing and the notebook scope, which are all caller concerns. A scope argument would let the model, and any instruction inside a source, choose which notebook to read (constraint 8). Runtime context over a closure because it is the harness's own channel for run-scoped values that the model cannot write: the tool, the compiled agent and the middleware stay free of per-answer values, and nested subagent graphs inherit the context without being handed the tool instance. The context holds a bound search rather than its parts so that the tool only depends on what it does itself, and the status goes out through `stream_writer` because the graph already orders a custom part with the rest of its stream. Sources ride on the tool result because that is where they are produced: the engine reads them off the stream it already translates, the forcing middleware reads them off the messages it is handed, eviction moves only the model-facing `content`, and a subagent's searches arrive the same way. None of these depends on a shared object or a second lookup. Only the numbering is per-run state, because two independent searches would otherwise both start at `[1]`. A callback instead of a middleware because run-config callbacks reach subagent graphs by propagation, and coverage should not depend on how deepagents assembles each subagent's stack. The empty-registry rule keeps D6's promise that an answer rests on the notebook: `RagAnswerEngine` never calls the model without chunks, and the agent must not be the engine that answers from its own knowledge. Postgres already holds a branching tree (D40–D41) that a thread-keyed checkpointer would contradict. Kept opt-in because an agent costs at least one extra model turn before the first token, and the retrieval eval cannot score answers: the switch waits for the judge metrics. **Amended (v1.24):** the harness is LangChain's `create_agent`, not `create_deep_agent`. Deep Agents always added `ls`/`read_file`/`write_file`/`edit_file`/`delete`/`glob`/`grep`/`task`, about 2.5k prompt tokens per model turn against 58 for `search_notebook` alone, and none of them serves a notebook Q&A; what it offered beyond that (subagents, eviction) is unused here. `deepagents` is dropped as a dependency. |

---

*This document is maintained alongside the codebase. When implementation diverges from this spec, update the spec — it's the source of truth for architecture discussions and interview prep.*