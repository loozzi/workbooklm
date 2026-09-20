# WorkbookLM — Detail Design & UML Document

> **Version:** 1.3
> **Author:** Nguyen Quang Thao
> **Date:** August 2026
> **Parent Documents:** Project Proposal v1.1, Architecture Detail v1.2
> **Status:** Living Document

> **Changelog v1.3** — Made the human-gate mechanism explicit as **END-based HITL**: pipelines apply a safe default and terminate rather than suspending on `interrupt()`. Added the review task lifecycle (§4.5) and the generic gate / corrective-run activity view (§6.5), reworked the ambiguous-merge branch in §6.4, and annotated UC-2 as the pattern's existing instance. Rationale in `hitl.md` §6; node contract in `architecture.md` §8.6 and D21.

> **Changelog v1.2** — Added LLM cost accounting to the behavioral views: the `LLM_CALL` entity in the ERD (§8), the ledger write in the Q&A sequence (§5.3), and `LLMClient` / `UsageSink` in the service-layer class diagram (§7.2). Specification lives in `architecture.md` §8.3.

> **Changelog v1.1** — Added the behavioral design for the planned Neo4j knowledge-graph layer: UC-9 (Explore Knowledge Graph) and UC-10 (Multi-Hop Q&A), the graph build state machine (§4.4), sequence diagrams for graph construction and graph-augmented retrieval (§5.6–5.7), the entity extraction/resolution activity diagram (§6.4), the property-graph data model (§8.1), and updated component, deployment, and traceability views. Everything graph-related is marked **Phase 8 — planned**; diagram elements for it are drawn with dashed edges.

---

## 1. Document Purpose

This document provides the detailed design of WorkbookLM through UML diagrams (Mermaid), use case specifications with full actor-system interaction flows, state machines, and process models. It bridges the gap between the architecture document (structural "how") and the actual implementation (behavioral "when and in what order").

---

## 2. Use Case Diagram

### 2.1 System-Level Use Case Diagram

```mermaid
graph TB
    subgraph Actors
        User((End User))
        Admin((Administrator))
        Worker((Async Worker))
        Scheduler((Eval Runner))
    end

    subgraph WorkbookLM System
        subgraph Access
            UC11[UC-11: Sign In with a Social Account]
            UC12[UC-12: Administer Users & Roles]
            AUDIT[Record Admin Action]
        end

        subgraph Notebook Management
            UC1[UC-1: Create / Manage Notebook]
            UC1a[UC-1a: Upload Document Source]
            UC1b[UC-1b: Submit URL Source]
            UC8[UC-8: Delete / Replace Source]
        end

        subgraph Source Discovery
            UC2[UC-2: Deep Search Internet Sources]
            UC2a[UC-2a: Select & Ingest Search Results]
        end

        subgraph Knowledge Interaction
            UC3[UC-3: Grounded Q&A with Citations]
            UC4[UC-4: Auto-Generated Summary]
            UC5[UC-5: Audio Overview]
        end

        subgraph KG["Knowledge Graph (Phase 8 · Planned)"]
            UC9[UC-9: Explore Knowledge Graph]
            UC10["UC-10: Multi-Hop / Thematic Q&A"]
        end

        subgraph Internal
            UC6[UC-6: CLI Retrieval]
            UC7[UC-7: Eval Pipeline Execution]
        end

        subgraph Background Processing
            BP1[Process Ingestion Job]
            BP2[Retry Failed Ingestion]
            BP3["Build Knowledge Graph (P8)"]
        end
    end

    User --> UC11
    User --> UC1
    User --> UC1a
    User --> UC1b
    User --> UC2
    User --> UC2a
    User --> UC3
    User --> UC4
    User --> UC5
    User --> UC8
    User -.-> UC9
    User -.-> UC10

    Admin --> UC11
    Admin --> UC12
    Admin -.->|"bypasses ownership,<br/>writes audit row"| UC1

    UC1 -.->|requires| UC11
    UC3 -.->|requires| UC11
    UC12 -.->|includes| AUDIT

    UC1a -.->|includes| BP1
    UC1b -.->|includes| BP1
    UC2a -.->|includes| BP1
    BP1 -.->|extends| BP2
    BP1 -.->|extends| BP3

    UC9 -.->|requires| BP3
    UC10 -.->|requires| BP3
    UC10 -.->|extends| UC3

    Worker --> BP1
    Worker --> BP2
    Worker -.-> BP3

    Scheduler --> UC6
    Scheduler --> UC7

    style UC9 stroke-dasharray: 5 5
    style UC10 stroke-dasharray: 5 5
    style BP3 stroke-dasharray: 5 5
```

Dashed elements are **Phase 8 (planned)**. Note that UC-10 *extends* UC-3 rather than replacing it: multi-hop Q&A is the same conversation surface with a different retrieval mode underneath, not a separate feature.

**Administrator is a role, not a separate actor class.** Every admin is also an end user with their own notebooks, and the diagram shows this: `Admin` participates in UC-11 exactly like `User`, and reaches UC-1 through the same route a user does — the only difference is that the ownership check is bypassed and an audit row is written. There is no admin-only copy of any notebook use case, because there is no admin-only code path through them.

Every use case except UC-11 has an implicit precondition: the caller is authenticated. Only the three where it changes the flow — UC-1, UC-3, and UC-12 — draw the edge, to keep the diagram readable.

### 2.2 Use Case Relationships

```mermaid
graph LR
    UC1a[Upload Document] -->|includes| VAL[Validate File]
    UC1a -->|includes| DEDUP[Deduplicate by Hash]
    UC1a -->|includes| STORE[Store to Object Storage]
    UC1a -->|includes| ENQUEUE[Enqueue Ingestion Job]

    UC1b[Submit URL] -->|includes| VAL_URL[Validate + Normalize URL]
    UC1b -->|includes| DEDUP
    UC1b -->|includes| ENQUEUE

    UC2a[Ingest Search Results] -->|includes| UC1b

    UC3[Grounded Q&A] -->|includes| REWRITE[Query Rewrite]
    UC3 -->|includes| SEARCH[Hybrid Search]
    UC3 -->|includes| RERANK[Rerank]
    UC3 -->|includes| GEN[Generate Answer]
    UC3 -->|includes| VERIFY[Verify Citations]

    UC4[Summary] -->|includes| SEARCH
    UC4 -->|includes| GEN

    UC5[Audio Overview] -->|includes| UC4
    UC5 -->|includes| TTS[TTS Conversion]

    BP1[Process Ingestion] -->|extends| BP2[Retry on Failure]

    BP1 -.->|extends| BP3[Build Graph — P8]
    BP3 -.->|includes| EXTRACT[Extract Entities\n& Relations]
    BP3 -.->|includes| RESOLVE[Resolve & Merge\nDuplicate Entities]
    BP3 -.->|includes| UPSERT_G[MERGE into Neo4j]
    BP3 -.->|includes| COMM[Detect Communities\n& Summarize]

    UC10[Multi-Hop Q&A — P8] -.->|extends| UC3
    UC10 -.->|includes| TRAVERSE[Graph Traversal]
    UC10 -.->|includes| RERANK
    UC10 -.->|includes| GEN
    UC10 -.->|includes| VERIFY

    UC9[Explore Graph — P8] -.->|includes| TRAVERSE
    UC9 -.->|includes| EVIDENCE[Resolve Edge\nto Evidence Chunks]
```

---

## 3. Detailed Use Case Specifications

### 3.1 UC-1: Create / Manage Notebook

| Field | Value |
|---|---|
| **ID** | UC-1 |
| **Name** | Create / Manage Notebook |
| **Actor** | End User |
| **Priority** | High |
| **Preconditions** | User has access to the application |
| **Postconditions** | A new notebook exists in PostgreSQL; user can add sources to it |
| **Trigger** | User clicks "New Notebook" in the UI |

**Main Flow:**

| Step | Actor | System |
|---|---|---|
| 1 | User clicks "New Notebook" | |
| 2 | | Display notebook creation form (name, description) |
| 3 | User enters name and optional description, clicks "Create" | |
| 4 | | Validate name is non-empty and ≤ 255 characters |
| 5 | | INSERT notebook record into PostgreSQL |
| 6 | | Create empty Qdrant collection `notebook_{id}` with dense + sparse vector config |
| 7 | | Return 201 with notebook details |
| 8 | | Redirect user to notebook workspace view |

**Alternative Flows:**

| ID | Condition | Flow |
|---|---|---|
| 1a | Name is empty or exceeds 255 chars | Return 422 validation error; display inline error on form |
| 1b | User lists notebooks | GET /notebooks returns all notebooks sorted by updated_at desc |
| 1c | User deletes notebook | Confirm via modal → DELETE cascade: sources, ingestion_jobs, chat sessions, Qdrant collection, object storage prefix |

---

### 3.2 UC-1a: Upload Document Source

| Field | Value |
|---|---|
| **ID** | UC-1a |
| **Name** | Upload Document Source |
| **Actor** | End User |
| **Priority** | High |
| **Preconditions** | Notebook exists; source count < `ingestion.max_sources_per_notebook` (50) |
| **Postconditions** | Source record in PostgreSQL (status: pending); original file in object storage; ingestion job enqueued |
| **Trigger** | User drags a file or clicks "Upload" in the source panel |

**Main Flow:**

| Step | Actor | System |
|---|---|---|
| 1 | User selects or drags a file (PDF, TXT or MD) | |
| 2 | | Frontend validates file extension client-side |
| 3 | | POST /notebooks/{id}/sources (multipart) |
| 4 | | Validate size ≤ `max_file_size_mb`, then extension → SourceType (never the client's Content-Type) |
| 5 | | Compute SHA-256 content_hash from file bytes |
| 6 | | Check (notebook_id, content_hash) uniqueness in PostgreSQL |
| 7 | | Check source count < `max_sources_per_notebook` |
| 8 | | Store file to object storage: `{notebook_id}/{source_id}/{filename}` |
| 9 | | INSERT source record (status: "pending"), COMMIT |
| 10 | | Enqueue `ingest_source(source_id)` to ARQ/Redis |
| 11 | | Return 202 Accepted `{ source_id, status }` |
| 12 | | Frontend shows source in panel with "Pending" badge |
| 13 | | Frontend begins polling GET /sources/{id} every 2 seconds |

Steps 8 and 9 are in that order deliberately: the bytes exist before any row points at them, so a crash in between leaves an invisible orphan blob rather than a visible source pointing at nothing. An `ingestion_jobs` row is *not* written — that table is still planned (architecture.md §4.1); ARQ owns the attempt state and `sources.status` owns what the user sees.

**Alternative Flows:**

| ID | Condition | Flow |
|---|---|---|
| 1a | File exceeds 50MB | Return 413; frontend shows "File too large (max 50MB)" |
| 1b | Unsupported file type | Return 422; frontend shows "Unsupported format" |
| 1c | Duplicate content_hash | Return 409 Conflict with existing source_id; frontend shows "This document already exists in this notebook" |
| 1d | Source count at limit | Return 422 `SOURCE_LIMIT_REACHED`; frontend shows "Maximum {max_sources_per_notebook} sources per notebook" |
| 1e | Object storage unreachable | Return 503; log error; frontend shows retry option |

**Exception Flows:**

| ID | Condition | Flow |
|---|---|---|
| E1 | DB write fails after storage write | Attempt cleanup of stored file; return 500 |
| E2 | Queue enqueue fails after DB write | Source stays "pending"; background health check detects orphaned pending sources and re-enqueues |

---

### 3.3 UC-1b: Submit URL Source

| Field | Value |
|---|---|
| **ID** | UC-1b |
| **Name** | Submit URL Source |
| **Actor** | End User |
| **Priority** | High |
| **Preconditions** | Notebook exists; source count < `ingestion.max_sources_per_notebook` (50) |
| **Postconditions** | Source record created (`source_type = web`, status: pending); ingestion job enqueued. **Nothing has been fetched yet** |
| **Trigger** | User pastes a URL and clicks "Add Source" |

**Main Flow:**

| Step | Actor | System |
|---|---|---|
| 1 | User pastes a URL into the source input field | |
| 2 | | Frontend validates URL format (basic regex) |
| 3 | | POST /notebooks/{id}/**add-url** with `{ "url": "https://..." }` |
| 4 | | Validate: parses, has a host, scheme is http/https, ≤ 500 characters |
| 5 | | Normalize the URL (architecture.md §6.2) and compute content_hash = SHA-256 of the normalized string |
| 6 | | Check (notebook_id, content_hash) uniqueness — this is "is this **link** already here?", not "is this content already here" (D23) |
| 7 | | Check source count < `max_sources_per_notebook` |
| 8 | | INSERT source (status: "pending", source_type: "web", filename: the URL as submitted, file_size_bytes: 0, storage_key: `{notebook_id}/{source_id}/source.html`, metadata_json.url: the normalized URL), COMMIT |
| 9 | | Enqueue `ingest_source(source_id)` to ARQ/Redis |
| 10 | | Return 202 Accepted `{ source_id, status }` |
| 11 | | Frontend shows the source with a "Pending" badge and polls GET /sources/{id} |

**Then, in the worker** (UC-BP-1, §6.1) — everything the network is involved in happens here, never in the request:

| Step | System |
|---|---|
| W1 | `WebLoader.fetch(url, method)` — one of three methods (D25), defaulting to `ingestion.fetch_method`: `manual` (httpx → HTML), `crawl4ai` (headless Chromium → Markdown), `jina` (`r.jina.ai` → Markdown). Every method enforces the same guards: timeout, redirect cap, response-size cap, and refusal of loopback/private/link-local addresses on every hop |
| W2 | PUT what came back to object storage — leaf `source.html` or `source.md` depending on the method; update `storage_key`, `file_size_bytes`, `metadata_json` (`final_url`, `title`, `content_type`, `fetch_method`, `fetched_at`, `content_sha256`) |
| W3 | `WebLoader.load(archived_file, metadata)` — trafilatura over HTML, or the Markdown's own headings when the reader already produced them |
| W4 | RecursiveChunker → embed → upsert to Qdrant → status `processed` |

**Alternative Flows:**

| ID | Condition | Flow |
|---|---|---|
| 1a | Invalid URL — unparseable, no host, wrong scheme, or > 500 chars | Return 422 `SOURCE_INVALID_URL` |
| 1b | The same normalized URL is already in this notebook | Return 409 `SOURCE_DUPLICATE` with the existing source_id |
| 1c | Source count at limit | Return 422 `SOURCE_LIMIT_REACHED` |
| 1d | A *different* URL that serves the same content as an existing source | **Accepted.** Ingested as a second source. See D23 — dedup answers at submit time, when only the URL is known |
| 1e | The page is unreachable, 404s, is too large, is not HTML, or resolves to a private address | The request already returned 202. The worker retries per `queue.max_tries`, then sets status `failed` with a human-readable `error_message`; the frontend shows a red badge and a retry option |

**Exception Flows:**

| ID | Condition | Flow |
|---|---|---|
| E1 | Queue enqueue fails after the commit | Source stays "pending" with no object behind its `storage_key`. Same recovery as UC-1a E2: a sweep re-enqueues sources left pending |
| E2 | Worker fetched and stored the page, then died before finishing | The retry re-fetches and overwrites `storage_key`. The write is idempotent by key, and the vector upsert is idempotent by deterministic point ID (D4), so a partial run leaves no duplicate chunks |

**Dropped from the original design:** a `HEAD` request with a 5s timeout in step 4 to check reachability. It put a third-party network call inside a request path, fetched the site twice, opened the SSRF surface in the API process rather than the worker, and still could not promise the page would be reachable a second later when the job ran. Reachability is reported the way every other ingestion failure is: `status = failed` plus `error_message`.

---

### 3.4 UC-2: Deep Search for Internet Sources

| Field | Value |
|---|---|
| **ID** | UC-2 |
| **Name** | Deep Search for Internet Sources |
| **Actor** | End User |
| **Priority** | Medium |
| **Preconditions** | Notebook exists |
| **Postconditions** | User sees ranked search results; no data is ingested yet |
| **Trigger** | User enters a search query in the "Discover Sources" panel |

**Main Flow:**

| Step | Actor | System |
|---|---|---|
| 1 | User types a research query (e.g., "transformer attention mechanism papers") | |
| 2 | User clicks "Search" | |
| 3 | | POST /notebooks/{id}/deep-search |
| 4 | | Execute web search via search API (Google/Bing/SearXNG) |
| 5 | | LLM re-ranks results by relevance to the query + notebook context |
| 6 | | Filter out URLs already in this notebook |
| 7 | | Return ranked results with title, snippet, URL, domain, relevance_score |
| 8 | | Frontend displays results as a selectable list with checkboxes |
| 9 | User reviews results and checks desired sources | |
| 10 | User clicks "Add Selected" | |
| 11 | | POST /notebooks/{id}/deep-search/ingest with selected URLs |
| 12 | | For each URL: create source record + enqueue ingestion (same as UC-1b) |
| 13 | | Return 202 with array of created sources |
| 14 | | Frontend shows newly added sources in source panel with "Pending" badges |

**Alternative Flows:**

| ID | Condition | Flow |
|---|---|---|
| 2a | No results found | Display "No relevant sources found. Try different keywords." |
| 2b | Search API rate-limited | Return 429; frontend shows "Search temporarily unavailable, try again shortly" |
| 2c | Some selected URLs fail validation | Ingest the valid ones; return partial success with per-URL status |

**This flow is the existing instance of END-based HITL** (`hitl.md` §6.4). Steps 1–8 are one complete unit of work that ends by returning ranked candidates; steps 9–14 are separate work begun by the user's selection. Nothing is held open between them — no server-side run waits at step 8, and a user who closes the tab leaves nothing suspended. The pattern was adopted here for ordinary reasons (a search result set is cheap to recompute, and holding a connection open for a human to read ten snippets is absurd); §4.5 and §6.5 generalize it to decisions where the stakes are higher.

---

### 3.5 UC-3: Grounded Q&A with Inline Citations

| Field | Value |
|---|---|
| **ID** | UC-3 |
| **Name** | Grounded Q&A with Inline Citations |
| **Actor** | End User |
| **Priority** | Critical |
| **Preconditions** | Notebook exists; at least 1 source with status "processed" |
| **Postconditions** | Answer stored in chat_messages, its citations as `chat_citations` + `chat_citation_chunks` rows (D34); no unverified claims in response |
| **Trigger** | User types a question in the chat panel and presses Enter |

**Main Flow:**

| Step | Actor | System |
|---|---|---|
| 1 | User types a question | |
| 2 | User presses Enter or clicks Send | |
| 3 | | POST /notebooks/{id}/chat → 202 {thread_id, session_id}; the client then opens GET /chat/threads/{id}/events (D35) |
| 4 | | Validate notebook has ≥ 1 processed source |
| 5 | | Create or resume chat_session |
| 6 | | INSERT user message into chat_messages |
| 7 | | **Query Rewrite:** Generate HyDE hypothetical document or multi-query expansion |
| 8 | | **Hybrid Search:** For each rewritten query, execute dense + sparse search against Qdrant collection |
| 9 | | **RRF Fusion:** Merge and deduplicate results using Reciprocal Rank Fusion |
| 10 | | **Rerank:** Score candidates with cross-encoder, take top-k |
| 11 | | **Generate:** Build prompt with system instructions + retrieved chunks + chat history + user query |
| 12 | | Stream LLM response token-by-token → `token` events on the thread's Redis stream |
| 13 | | Parse structured citation output from LLM response |
| 14 | | **Verify:** For each (claim, chunk_id) pair, check semantic similarity ≥ threshold |
| 15 | | Emit `citation` events with verified/unverified flag |
| 16 | | Emit `done` — terminal, and always reached: a crash or a shutdown emits `error` instead (D35) |
| 17 | | INSERT assistant message, then its citation and citation-chunk rows, in one flush (D34) |
| 18 | | Frontend renders completed answer with clickable citation chips |

**Alternative Flows:**

| ID | Condition | Flow |
|---|---|---|
| 3a | No processed sources | Return 422 "No sources have been processed yet. Please wait for ingestion to complete." |
| 3b | Retrieval returns 0 chunks | Generate answer stating "I couldn't find relevant information in your sources for this question." |
| 3c | User provides session_id | Load previous chat_messages as context for multi-turn conversation |
| 3d | Some citations fail verification | Include in response with `verified: false` and lower confidence; frontend renders these with a visual distinction (dimmed or warning icon) |

**Exception Flows:**

| ID | Condition | Flow |
|---|---|---|
| E1 | LLM API timeout or rate limit | Emit `error` on the thread; frontend shows "Generation failed, please try again" with retry button |
| E2 | Qdrant unreachable | Return 503; log alert |
| E3 | Stream interrupted mid-response (client disconnects, tunnel drops, screen locks) | **The run continues** (D35). The frontend reopens `GET /chat/threads/{id}/events` with `Last-Event-ID` and receives the rest; the answer is persisted by the run when it finishes, regardless of who was watching. Recoverable for `chat.thread_ttl_seconds`, after which the completed answer is still in `GET /chat/sessions/{id}/messages` |
| E4 | User presses Stop | `DELETE /chat/threads/{id}`: the run winds up, the partial answer is persisted with `stopped = true`, and the thread ends with `done` + `stopped: true`. A run that ignores the signal is cancelled after the grace period and ends with `error` |
| E5 | API shuts down mid-run (deploy) | Shutdown drains for `chat.shutdown_grace_seconds`; a run that does not finish in time is cancelled and its thread ends with `error`, so no client waits on a dead thread |

---

### 3.6 UC-4: Auto-Generated Notebook Summary

| Field | Value |
|---|---|
| **ID** | UC-4 |
| **Name** | Auto-Generated Notebook Summary |
| **Actor** | End User |
| **Priority** | Medium |
| **Preconditions** | Notebook has ≥ 1 processed source |
| **Postconditions** | Summary displayed with citation references |
| **Trigger** | User clicks "Generate Summary" button |

**Main Flow:**

| Step | Actor | System |
|---|---|---|
| 1 | User clicks "Generate Summary" | |
| 2 | | POST /notebooks/{id}/summary (SSE) |
| 3 | | Retrieve all chunks grouped by source |
| 4 | | **Map phase:** For each source, generate a per-source summary using representative chunks |
| 5 | | **Reduce phase:** Combine per-source summaries into a unified notebook summary with cross-source themes |
| 6 | | Attach citation references to key claims |
| 7 | | Stream summary via SSE |
| 8 | | Frontend renders summary with inline citation chips |

**Alternative Flows:**

| ID | Condition | Flow |
|---|---|---|
| 4a | User selects subset of sources | Only include chunks from selected sources in map phase |
| 4b | Single source in notebook | Skip map-reduce; generate direct summary |

---

### 3.7 UC-5: Audio Overview (Stretch Goal)

| Field | Value |
|---|---|
| **ID** | UC-5 |
| **Name** | Audio Overview |
| **Actor** | End User |
| **Priority** | Low (Stretch) |
| **Preconditions** | Notebook has ≥ 1 processed source; TTS service available |
| **Postconditions** | Audio file generated and playable in browser |
| **Trigger** | User clicks "Generate Audio Overview" |

**Main Flow:**

| Step | Actor | System |
|---|---|---|
| 1 | User clicks "Generate Audio Overview" | |
| 2 | | Generate notebook summary (UC-4 internally, non-streaming) |
| 3 | | Transform summary into conversational script (natural speaking cadence, transitions between topics) |
| 4 | | Send script to TTS pipeline |
| 5 | | Store generated audio file in object storage |
| 6 | | Return audio URL to frontend |
| 7 | | Frontend renders audio player with playback controls |

---

### 3.8 UC-8: Delete / Replace Source

| Field | Value |
|---|---|
| **ID** | UC-8 |
| **Name** | Delete / Replace Source |
| **Actor** | End User |
| **Priority** | Medium |
| **Preconditions** | Source exists in notebook |
| **Postconditions** | Source and all its chunks removed; Qdrant points deleted |
| **Trigger** | User clicks delete icon on a source in the source panel |

**Main Flow (Delete):**

| Step | Actor | System |
|---|---|---|
| 1 | User clicks delete icon on a source | |
| 2 | | Frontend shows confirmation modal: "Remove this source? Its chunks will be deleted from the knowledge base." |
| 3 | User confirms | |
| 4 | | DELETE /sources/{id} |
| 5 | | Delete all Qdrant points where payload.source_id == source_id |
| 6 | | Delete file from object storage |
| 7 | | DELETE source record from PostgreSQL (cascades to ingestion_jobs) |
| 8 | | Return 204 |
| 9 | | Frontend removes source from panel |

**Alternative Flow (Replace):**

| ID | Condition | Flow |
|---|---|---|
| 8a | User uploads a new version of the same document | Delete existing source (steps 4-8 above), then create new source (UC-1a). content_hash will differ, so deduplication won't block it. |

---

### 3.9 UC-9: Explore Knowledge Graph *(Phase 8 — planned)*

| Field | Value |
|---|---|
| **ID** | UC-9 |
| **Name** | Explore Knowledge Graph |
| **Actor** | End User |
| **Priority** | Medium (Phase 8) |
| **Preconditions** | Notebook has `graph_enabled = true` and ≥ 1 source with `graph_status = completed` |
| **Postconditions** | None — this use case is read-only |
| **Trigger** | User opens the "Graph" tab in the notebook workspace |

**Main Flow:**

| Step | Actor | System |
|---|---|---|
| 1 | User opens the Graph tab | |
| 2 | | GET /notebooks/{id}/graph |
| 3 | | Cypher: fetch entities + relations scoped to `notebook_id`, ordered by mention count, capped at `max_nodes` (default 200) |
| 4 | | Return nodes, edges, and community assignments; set `truncated: true` if the cap was hit |
| 5 | | Frontend renders a force-directed graph, coloring nodes by community and sizing by mention count |
| 6 | User clicks an entity node | |
| 7 | | GET /notebooks/{id}/graph/entities/{entity_id} |
| 8 | | Return the entity's description, aliases, direct neighbors, and every chunk that mentions it |
| 9 | | Frontend opens a side panel listing evidence passages with source + page references |
| 10 | User clicks a relationship edge | |
| 11 | | Frontend resolves `evidence_chunk_ids` on the edge and displays the exact passages the relation was extracted from |
| 12 | User clicks an evidence passage | |
| 13 | | Frontend deep-links into the source viewer at that page/section — the same navigation target as a chat citation chip |

**Alternative Flows:**

| ID | Condition | Flow |
|---|---|---|
| 9a | Graph not built for this notebook | Show an empty state with a "Build knowledge graph" button and an estimate of extraction cost/time; clicking it calls POST /notebooks/{id}/graph/build |
| 9b | Graph build in progress | Show per-source progress from GET /notebooks/{id}/graph/status; poll every 3s |
| 9c | Graph exceeds `max_nodes` | Return the top-N entities by mention count with `truncated: true`; frontend offers filters by entity type and by community |
| 9d | User filters by entity type | Re-query with a type filter; traversal is scoped but evidence resolution is unchanged |

**Exception Flows:**

| ID | Condition | Flow |
|---|---|---|
| E1 | Neo4j unreachable | Return 503 for graph routes only. Chat, search, and summary continue working normally — the frontend hides the Graph tab rather than showing a broken app. |

---

### 3.10 UC-10: Multi-Hop / Thematic Q&A *(Phase 8 — planned)*

| Field | Value |
|---|---|
| **ID** | UC-10 |
| **Name** | Multi-Hop / Thematic Q&A |
| **Actor** | End User |
| **Priority** | High (Phase 8) |
| **Preconditions** | Same as UC-3, plus a completed graph for the notebook |
| **Postconditions** | Answer stored in chat_messages with citations; graph context recorded for transparency |
| **Trigger** | Same chat input as UC-3 — no separate UI |

**Main Flow (deltas from UC-3 only):**

| Step | Actor | System |
|---|---|---|
| 1–6 | | Identical to UC-3 (validate, session, persist user message) |
| 7 | | **Route:** classify the question — entity-centric / multi-hop → `local`; thematic ("main themes", "how do sources compare") → `global`; otherwise → `hybrid` |
| 8 | | **Vector path:** rewrite + hybrid search, exactly as UC-3 |
| 9 | | **Graph path (concurrent):** resolve anchor entities from the query and from top vector chunks |
| 10 | | Cypher: k-hop neighborhood scoped by `notebook_id`; collect evidence chunks from `:MENTIONS` and `RELATED_TO.evidence_chunk_ids` |
| 11 | | For `global` mode: read community summaries at `community_level` instead of traversing, then map-reduce over them |
| 12 | | **Fuse:** RRF across vector and graph candidate lists, weighted by `graph_weight` |
| 13 | | Emit SSE `graph_context` event (anchor entities, hops, subgraph chunk IDs) so the UI can show the reasoning path |
| 14–18 | | Identical to UC-3: rerank → generate → verify citations → persist |

**Alternative Flows:**

| ID | Condition | Flow |
|---|---|---|
| 10a | Graph disabled or not built | Silently fall back to UC-3 behavior (vector-only). No error surfaced — the user gets a normal answer |
| 10b | Neo4j unreachable mid-query | Log warning, drop graph candidates, continue with vector results. Answer quality degrades; availability does not |
| 10c | No anchor entities resolved from the query | Skip graph traversal; behave as UC-3 |
| 10d | Graph traversal exceeds latency budget (default 800ms) | Cancel the traversal task, proceed with whatever vector candidates exist |

**Note on grounding:** graph retrieval contributes *chunks*, never raw triples, into the prompt. Steps 14–18 are therefore byte-for-byte the UC-3 flow, and citation verification applies to graph-sourced claims with no special handling. A relation the LLM extracted but cannot be traced to a chunk never reaches the prompt.

---

### 3.11 UC-11: Sign In with a Social Account

| Field | Value |
|---|---|
| **ID** | UC-11 |
| **Name** | Sign In with a Social Account |
| **Actor** | End User (an Administrator signs in identically) |
| **Priority** | High |
| **Preconditions** | None — this is the only use case with no authentication precondition |
| **Postconditions** | The browser holds a valid Firebase ID token; a `users` row exists for the caller |
| **Trigger** | User opens the app unauthenticated, or a request returns `AUTH_MISSING_TOKEN` |

**Main Flow:**

| Step | Actor | System |
|---|---|---|
| 1 | User clicks "Continue with Google" | |
| 2 | | Frontend calls the Firebase SDK; a provider popup opens. **The API is not involved** |
| 3 | User authorizes with the provider | |
| 4 | | Firebase returns an ID token (RS256, ≤1h) and a refresh token to the browser |
| 5 | | Frontend calls `GET /me` with `Authorization: Bearer <token>` |
| 6 | | API verifies the signature against cached public keys — no network call — then `iss`, `aud`, `exp` |
| 7 | | `SELECT` users by `firebase_uid` |
| 8 | | **First sign-in only:** INSERT a `users` row. Role is `admin` if the email is in `bootstrap_admin_emails`, else `user` |
| 9 | | Check `is_active`; refresh `display_name` and `photo_url` from the token |
| 10 | | Return 200 with profile, role, and notebook count |
| 11 | | Frontend stores nothing but the SDK's own session; it renders admin chrome only if `role == "admin"` |

**Alternative Flows:**

| ID | Condition | Flow |
|---|---|---|
| 11a | User cancels the provider popup | No request is made. The sign-in screen stays; nothing is logged server-side because nothing reached the server |
| 11b | Token expired mid-session | 401 `AUTH_TOKEN_EXPIRED` → SDK refreshes silently → **retry the original request once**. The user sees nothing |
| 11c | Signature invalid, wrong `aud`, or wrong `iss` | 401 `AUTH_INVALID_TOKEN` → clear the SDK session and return to sign-in. Not retried |
| 11d | `is_active = false` | 403 `AUTH_ACCOUNT_DISABLED` → terminal message. Not retried, and the SDK session is left intact so support can identify the account |
| 11e | Two first requests race | `INSERT … ON CONFLICT (firebase_uid) DO UPDATE` — one user row, no integrity error |
| 11f | Same email, second provider (GitHub after Google) | Firebase links to the same `sub`; `auth_providers` gains an entry. It is the same WorkbookLM user, and their notebooks are all there |

**Note on what is absent:** there is no server-side step between 1 and 5. No login endpoint is called, no password is transmitted, no OAuth redirect is handled by this application, and no session is created. Step 6 is the first time the API learns that any of this happened. Distinguishing 11b from 11c is what keeps this design from signing users out every hour.

---

### 3.12 UC-12: Administer Users & Roles

| Field | Value |
|---|---|
| **ID** | UC-12 |
| **Name** | Administer Users & Roles |
| **Actor** | Administrator |
| **Priority** | Medium |
| **Preconditions** | Caller is authenticated and `role == "admin"` |
| **Postconditions** | The target user's role or active status is changed; an `admin_actions` row records it |
| **Trigger** | Admin opens the admin console |

**Main Flow:**

| Step | Actor | System |
|---|---|---|
| 1 | Admin opens `/admin` | |
| 2 | | `require_admin` verifies the token and the role; a non-admin gets 403 `AUTH_FORBIDDEN` |
| 3 | | `GET /admin/users` — list with notebook counts and spend totals |
| 4 | Admin selects a user, sets role to `admin` | |
| 5 | | `PATCH /admin/users/{id}` — reject self-modification (409), reject demoting the last active admin (409) |
| 6 | | UPDATE `users.role` inside a transaction |
| 7 | | INSERT `admin_actions`: `change_role`, `detail_json: {"from":"user","to":"admin"}` |
| 8 | | Return 200 with the updated user |
| 9 | | The target's **next request** sees the new role — no token refresh required |

**Alternative Flows:**

| ID | Condition | Flow |
|---|---|---|
| 12a | Admin deactivates a user | Set `is_active = false` + audit row. Effective on the target's next request; their existing token keeps its signature but stops being accepted |
| 12b | Admin tries to demote or deactivate themselves | 409 `ADMIN_SELF_MODIFICATION` |
| 12c | Admin demotes the last active admin | 409 `ADMIN_LAST_ACTIVE` — the system refuses to leave itself unadministered |
| 12d | Admin opens another user's notebook | Served normally (ownership bypassed) **and** an `admin_actions` row is written: `read_notebook`, with `target_owner_id` |
| 12e | Admin opens one of their **own** notebooks | Ordinary user action. **No audit row** — a log that records routine work stops being read |
| 12f | Admin reviews the audit log | `GET /admin/audit`, filterable by admin and target. There is no route that deletes a row, and `admin_user_id` is `ON DELETE RESTRICT` |

**Note on scope:** an admin can read any user's sources and conversations. This is stated rather than fenced off because the alternative does not survive contact with support work — diagnosing a failed ingestion means reading the source, and an admin who can delete a notebook can already destroy its contents. The audit trail is what makes that reach accountable, and 12e is what keeps the trail worth reading.

---

## 4. State Machine Diagrams

### 4.1 Source Status Lifecycle

```mermaid
stateDiagram-v2
    [*] --> pending : Source created\n(upload stored / URL accepted,\njob enqueued)

    pending --> processing : Worker picks up job

    processing --> processed : Ingestion succeeds\n(chunks in Qdrant)
    processing --> failed : Ingestion fails\n(all retries exhausted)

    failed --> pending : User clicks "Retry"\n(new job enqueued)
    failed --> [*] : User deletes source

    processed --> [*] : User deletes source

    note right of pending
        Upload: the file is already
        in object storage.
        Web: nothing is fetched yet —
        storage_key is reserved,
        file_size_bytes is 0.
        No chunks in Qdrant either way.
    end note

    note right of processing
        Worker is running:
        (fetch →) load → chunk →
        embed → upsert.
        A retry stays in this state —
        a source about to be retried
        is not a failed source.
    end note

    note right of processed
        Chunks searchable in Qdrant.
        chunk_count populated.
        Frontend shows green check.
    end note

    note right of failed
        error_message populated.
        Retries are exhausted.
        Frontend shows red X + retry.
    end note
```

### 4.2 Ingestion Job Status Lifecycle *(planned — `ingestion_jobs` is not implemented)*

Today this lifecycle exists only inside ARQ: `job_try` is the retry counter, `Retry(defer=...)` is the schedule, and the state a user can observe is `sources.status`. The diagram is what the table would record once there is a reason to keep history across attempts (architecture.md §4.1).

```mermaid
stateDiagram-v2
    [*] --> queued : Job enqueued\nto ARQ/Redis

    queued --> running : Worker dequeues job

    running --> completed : Pipeline succeeds
    running --> failed : Pipeline throws exception

    failed --> queued : retry_count < max_retries\n(ARQ auto-retry\nwith backoff)
    failed --> dead : retry_count >= max_retries\n(permanently failed)

    completed --> [*]
    dead --> [*]

    note right of queued
        Waiting in Redis queue.
        Source status: pending.
    end note

    note right of running
        started_at set.
        Source status: processing.
    end note

    note right of dead
        All retries exhausted.
        Source status: failed.
        Requires manual retry or investigation.
    end note
```

### 4.3 Chat Session Lifecycle

```mermaid
stateDiagram-v2
    [*] --> created : User sends first message\n(no session_id provided)

    created --> active : System generates response

    active --> active : User sends follow-up\n(session_id provided)

    active --> [*] : Notebook deleted\n(cascade)

    note right of created
        session auto-titled
        from first user message
    end note

    note right of active
        Messages accumulate.
        History sent as context
        to LLM on each turn.
    end note
```

### 4.4 Source Graph Status Lifecycle *(Phase 8 — planned)*

`graph_status` is a **second, orthogonal state machine** on the same source row. It only starts moving once `status` has already reached `completed`, and it can fail without affecting `status`. This is the whole safety argument for the graph layer expressed as a state diagram.

```mermaid
stateDiagram-v2
    [*] --> not_started : Source created

    not_started --> not_started : Source completes ingestion\nbut notebook.graph_enabled = false

    not_started --> pending : Source status = completed\nAND graph_enabled = true\n(graph job enqueued)

    pending --> processing : Graph worker picks up job

    processing --> completed : Entities + relations\nmerged into Neo4j
    processing --> failed : Extraction or Neo4j\nwrite fails

    failed --> pending : Retry (auto via ARQ,\nor user-triggered)

    completed --> pending : User rebuilds graph\n(e.g. new entity types)

    completed --> [*] : Source or graph deleted
    failed --> [*] : Source or graph deleted

    note right of not_started
        Default for every source.
        Vector search fully works.
        Graph tab hidden.
    end note

    note right of processing
        LLM extraction running.
        Source is ALREADY searchable —
        the user is not blocked.
    end note

    note right of failed
        source.status stays "processed".
        Search unaffected.
        Graph tab shows partial coverage.
    end note

    note right of completed
        entity_count populated.
        Source contributes to
        graph retrieval + communities.
    end note
```

**Invariant:** no transition in this diagram can move `sources.status` out of `completed`. A notebook with three graph-completed sources and two graph-failed sources is a valid, useful state — the graph simply covers less of the corpus, and vector retrieval still covers all of it.


### 4.5 Review Task Lifecycle *(Phase 9c — planned)*

A gate node never suspends its pipeline; it applies a safe default, writes a `review_tasks` row, and ends. That row — not a paused graph — is what carries the pending decision forward. This state machine is therefore the complete runtime representation of "a human still owes us an answer."

```mermaid
stateDiagram-v2
    [*] --> open : Gate node routes to END\nafter applying the safe default

    open --> resolved : Curator submits a decision\nvia the resolve endpoint
    open --> dismissed : Curator skips without deciding
    open --> expired : payload_version unrecognized\nby the resuming worker

    resolved --> [*]
    dismissed --> [*]
    expired --> [*]

    note right of open
        The safe default is ALREADY
        in force. The system is in a
        correct, usable state and
        stays there indefinitely.
    end note

    note right of resolved
        Corrective types only:
        enqueue an ARQ job that starts
        a NEW graph run at resume_entry.
        Label-only types stop here.
    end note

    note right of expired
        Schema drifted under an open row.
        Costs a label, never an outcome —
        the default never stopped applying.
    end note
```

**The absorbing states are all equivalent from the system's point of view.** `dismissed` and `expired` differ from `resolved` only in whether a label and a corrective run were produced; none of the three can leave the notebook in a worse state than `open` did. That is the property that makes an unattended queue harmless, and it exists because of the ordering inside the gate node (`hitl.md` §6.1), not because of anything in this diagram.

**There is no `awaiting_human` or `paused` state, deliberately.** Such a state would imply a run holding resources and a default not yet applied — which is precisely the design that was rejected in `architecture.md` D21.

---

## 5. Sequence Diagrams

### 5.1 Document Upload & Ingestion (UC-1a + Background Processing)

```mermaid
sequenceDiagram
    actor User
    participant FE as Frontend (React)
    participant API as FastAPI
    participant DB as PostgreSQL
    participant OS as Object Storage
    participant Q as Redis/ARQ Queue
    participant W as Async Worker
    participant RAG as RAG Engine
    participant QD as Qdrant
    participant OL as Ollama

    User->>FE: Drag & drop PDF file
    FE->>FE: Client-side validation (type, size)
    FE->>API: POST /notebooks/{id}/sources (multipart)

    API->>API: Validate size, extension → SourceType
    API->>API: Compute SHA-256 content_hash
    API->>DB: SELECT WHERE (notebook_id, content_hash)
    DB-->>API: No duplicate found

    API->>OS: PUT {notebook_id}/{source_id}/{filename}
    OS-->>API: Stored OK

    API->>DB: INSERT source (status: pending) + COMMIT
    API->>Q: enqueue_job("ingest_source", source_id)
    API-->>FE: 202 Accepted { source_id, status: pending }

    FE->>User: Show source with "Pending" badge

    loop Poll every 2 seconds
        FE->>API: GET /sources/{source_id}
        API->>DB: SELECT source status
        DB-->>API: status: pending
        API-->>FE: { status: pending }
    end

    Q->>W: Dequeue ingest_source(source_id)
    W->>DB: SELECT source; UPDATE status → processing + COMMIT

    W->>OS: GET {notebook_id}/{source_id}/{filename}
    OS-->>W: File bytes → /tmp/

    W->>RAG: IngestionService.ingest(file_path, metadata)

    RAG->>RAG: PdfLoader.load() → LoadedDocument
    RAG->>RAG: StructuralChunker.chunk() → Chunk[]
    RAG->>OL: Embed batch (chunk texts)
    OL-->>RAG: Dense vectors[]
    RAG->>QD: Upsert points (dense + sparse + payload)
    QD-->>RAG: OK

    RAG-->>W: IngestionResult { chunk_count: 47 }

    W->>DB: UPDATE source status → processed, chunk_count: 47
    W->>W: Delete temp file

    FE->>API: GET /sources/{source_id}
    API->>DB: SELECT source status
    DB-->>API: status: processed
    API-->>FE: { status: processed, chunk_count: 47 }

    FE->>User: Update badge to green ✓ (47 chunks)
```

**URL submission (UC-1b) — only the first four steps differ.** The request never touches the network, and the write to object storage moves from the API to the worker:

```mermaid
sequenceDiagram
    actor User
    participant FE as Frontend (React)
    participant API as FastAPI
    participant DB as PostgreSQL
    participant Q as Redis/ARQ Queue
    participant W as Async Worker
    participant WEB as Target website
    participant OS as Object Storage
    participant RAG as RAG Engine

    User->>FE: Paste https://example.com/article
    FE->>API: POST /notebooks/{id}/add-url { url }

    API->>API: Validate scheme/host/length; normalize URL
    API->>API: content_hash = SHA-256(normalized URL)
    API->>DB: SELECT WHERE (notebook_id, content_hash)
    DB-->>API: No duplicate link found

    Note over API: No fetch, no HEAD, no object written
    API->>DB: INSERT source (web, pending, size 0,<br/>storage_key reserved) + COMMIT
    API->>Q: enqueue_job("ingest_source", source_id)
    API-->>FE: 202 Accepted { source_id, status: pending }

    Q->>W: Dequeue ingest_source(source_id)
    W->>DB: UPDATE status → processing + COMMIT

    W->>WEB: WebLoader.fetch(url, method)<br/>manual: httpx · crawl4ai: headless browser · jina: r.jina.ai
    Note over W,WEB: Every method: refuse private/loopback addresses<br/>on every redirect hop; cap body size; cap redirects
    WEB-->>W: 200 text/html (final_url after redirects)

    W->>OS: PUT {notebook_id}/{source_id}/source.html|.md
    W->>DB: UPDATE storage_key, file_size_bytes, metadata_json<br/>(final_url, title, content_type, fetch_method, fetched_at)

    W->>RAG: IngestionService.ingest(archived_file, metadata)
    RAG->>RAG: WebLoader.load() → trafilatura strips boilerplate
    RAG->>RAG: RecursiveChunker.chunk() → embed → upsert
    RAG-->>W: IngestionResult { chunk_count: 12 }

    W->>DB: UPDATE source status → processed, chunk_count: 12
```
### 5.2 Ingestion Failure & Retry

```mermaid
sequenceDiagram
    participant Q as Redis/ARQ Queue
    participant W as Async Worker
    participant DB as PostgreSQL
    participant RAG as RAG Engine
    participant OL as Ollama

    Q->>W: Dequeue job(source_id)
    W->>DB: UPDATE source → processing

    W->>RAG: IngestionService.ingest(...)
    RAG->>OL: Embed batch
    OL--xRAG: Connection timeout

    RAG-->>W: raise EmbeddingError("Ollama timeout")

    W->>DB: UPDATE source → failed, error: "Ollama timeout"
    W->>DB: UPDATE job → failed, retry_count: 1

    Note over Q,W: ARQ waits 30s × backoff multiplier

    Q->>W: Retry job (attempt 2)
    W->>DB: UPDATE source → processing
    W->>RAG: IngestionService.ingest(...)
    RAG->>OL: Embed batch
    OL-->>RAG: Vectors OK
    RAG-->>W: IngestionResult { chunk_count: 47 }

    W->>DB: UPDATE source → processed
    W->>DB: UPDATE job → completed
```

### 5.3 Grounded Q&A with Citations (UC-3)

```mermaid
sequenceDiagram
    actor User
    participant FE as Frontend (React)
    participant API as FastAPI
    participant DB as PostgreSQL
    participant RP as Retrieval Pipeline
    participant QR as Query Rewriter
    participant HS as Hybrid Search
    participant QD as Qdrant
    participant OL as Ollama
    participant RR as Reranker
    participant GS as Generation Service
    participant LLM as LLM API
    participant CV as Citation Verifier

    User->>FE: Type question + press Enter
    FE->>API: POST /notebooks/{id}/chat
    API-->>FE: 202 {thread_id, session_id}
    FE->>API: GET /chat/threads/{id}/events (SSE, resumable)

    API->>DB: Validate notebook has processed sources
    API->>DB: Load chat history (if session_id)
    API->>DB: INSERT user message

    API->>RP: retrieve(query, collection, config)

    RP->>QR: rewrite(query)
    QR->>LLM: Generate HyDE hypothetical document
    LLM-->>QR: Hypothetical answer text
    QR-->>RP: rewritten_queries[]

    loop For each rewritten query
        RP->>HS: search(query, collection)
        HS->>OL: Embed query → dense vector
        OL-->>HS: Query vector
        HS->>QD: Dense search (cosine, top-20)
        QD-->>HS: Dense results
        HS->>QD: Sparse search (BM25, top-20)
        QD-->>HS: Sparse results
        HS->>HS: RRF fusion → merged scores
        HS-->>RP: Candidate chunks
    end

    RP->>RP: Deduplicate across queries
    RP->>RR: rerank(query, candidates, top_k=5)
    RR-->>RP: Ranked top-5 chunks

    RP-->>API: RetrievalResult

    API->>GS: generate_answer(query, chunks, history, stream=True)

    GS->>LLM: Prompt with chunks + instructions

    loop Token streaming
        LLM-->>GS: Token
        GS-->>API: AnswerStreamEvent(token)
        API->>Redis: XADD token → SSE frame to FE
        FE->>User: Render token in chat bubble
    end

    GS->>GS: Parse citations from structured output

    GS->>CV: verify(cited_answer)
    loop For each (claim, chunk_id) pair
        CV->>OL: Embed claim
        OL-->>CV: Claim vector
        CV->>CV: Cosine similarity(claim_vec, chunk_vec)
        CV->>CV: similarity ≥ 0.75 → verified: true
    end
    CV-->>GS: Verified CitedAnswer

    GS-->>API: Citation events + done event
    API->>Redis: XADD citation (×N) → SSE frames
    API->>Redis: XADD done → SSE frame; a disconnected FE replays it later

    API->>DB: INSERT assistant message + chat_citations + chat_citation_chunks
    API->>DB: BATCH INSERT llm_calls (rewrite + generate) with message_id

    FE->>User: Render citation chips (clickable)
```

**On the last database write:** the `LLMClient` wrapper behind `QueryRewriter` and `GenerationService` appends an `LLMUsage` record to a per-request sink as each provider call returns. The route drains that sink only after the stream closes, because token usage arrives on the provider's final chunk — there is nothing to write earlier. Both writes are best-effort: a failure inserting the ledger is logged and swallowed, since the user already has their answer (`architecture.md` §8.3).

### 5.4 Deep Search & Selective Ingestion (UC-2)

```mermaid
sequenceDiagram
    actor User
    participant FE as Frontend (React)
    participant API as FastAPI
    participant WS as Web Search API
    participant LLM as LLM API
    participant DB as PostgreSQL
    participant Q as Redis/ARQ Queue

    User->>FE: Enter search query
    FE->>API: POST /notebooks/{id}/deep-search

    API->>WS: Search(query, max_results=10)
    WS-->>API: Raw search results

    API->>DB: SELECT existing URLs in notebook
    API->>API: Filter out already-ingested URLs

    API->>LLM: Re-rank results by relevance to query + notebook context
    LLM-->>API: Ranked & scored results

    API-->>FE: SearchResult[] with title, snippet, url, score
    FE->>User: Display selectable result cards

    User->>FE: Check 3 results, click "Add Selected"
    FE->>API: POST /notebooks/{id}/deep-search/ingest { urls[] }

    loop For each selected URL
        API->>DB: Check duplicate (notebook_id, url_hash)
        API->>DB: INSERT source (status: pending)
        API->>DB: INSERT ingestion_job
        API->>Q: Enqueue ingestion job
    end

    API-->>FE: 202 { sources: [{id, url, status: pending}, ...] }
    FE->>User: Show 3 new sources with "Pending" badges

    Note over Q: Worker processes each URL asynchronously (same as UC-1b)
```

### 5.5 Notebook Summary Generation (UC-4)

```mermaid
sequenceDiagram
    actor User
    participant FE as Frontend (React)
    participant API as FastAPI
    participant DB as PostgreSQL
    participant QD as Qdrant
    participant LLM as LLM API

    User->>FE: Click "Generate Summary"
    FE->>API: POST /notebooks/{id}/summary (SSE)

    API->>DB: Get all processed sources for notebook

    Note over API: Map Phase

    loop For each source
        API->>QD: Fetch chunks WHERE source_id = {id} (scroll all)
        QD-->>API: Source chunks[]
        API->>LLM: Summarize this source's chunks
        LLM-->>API: Per-source summary + key claims
    end

    Note over API: Reduce Phase

    API->>LLM: Combine per-source summaries into unified overview with cross-source themes
    
    loop Token streaming
        LLM-->>API: Token
        API-->>FE: SSE event: token
        FE->>User: Render summary text
    end

    API-->>FE: SSE event: citations[]
    API-->>FE: SSE event: done

    FE->>User: Display complete summary with citation chips
```

### 5.6 Knowledge Graph Construction *(Phase 8 — planned)*

```mermaid
sequenceDiagram
    participant IW as Ingestion Worker
    participant DB as PostgreSQL
    participant Q as Redis/ARQ (graph queue)
    participant GW as Graph Worker
    participant QD as Qdrant
    participant EX as GraphExtractor
    participant LLM as LLM API
    participant ER as EntityResolver
    participant OL as Ollama
    participant N4J as Neo4j

    Note over IW: Source has just reached status = processed

    IW->>DB: SELECT notebooks.graph_enabled
    alt graph_enabled = false
        DB-->>IW: false
        Note over IW: Stop. This is Phase 1-7 behavior.
    else graph_enabled = true
        DB-->>IW: true
        IW->>DB: INSERT graph_job (status: queued)
        IW->>Q: Enqueue build_graph(source_id, notebook_id)
    end

    Q->>GW: Dequeue build_graph job
    GW->>DB: UPDATE sources.graph_status → processing

    GW->>QD: Scroll all points WHERE source_id = {id}
    QD-->>GW: Chunk texts + metadata

    loop For each batch of 5 chunks
        GW->>EX: extract(chunk_batch)
        EX->>LLM: Extraction prompt (structured output)
        LLM-->>EX: entities[] + relations[]
        EX->>EX: Drop relations without evidence_chunk_ids
        EX-->>GW: ExtractionResult
    end

    GW->>ER: resolve(entities, notebook_id)
    ER->>N4J: MATCH existing entities by normalized_name
    N4J-->>ER: Candidate matches
    ER->>OL: Embed unmatched entity names
    OL-->>ER: Name vectors
    ER->>ER: Merge where similarity ≥ 0.92, append aliases
    ER-->>GW: ResolvedEntity[]

    GW->>N4J: MERGE (:Notebook)-[:HAS_SOURCE]->(:Source)-[:HAS_CHUNK]->(:Chunk)
    GW->>N4J: MERGE (:Entity) nodes + type labels
    GW->>N4J: MERGE (:Chunk)-[:MENTIONS]->(:Entity)
    GW->>N4J: MERGE (:Entity)-[:RELATED_TO {evidence_chunk_ids}]->(:Entity)
    N4J-->>GW: OK

    GW->>DB: Any other graph_jobs pending for this notebook?
    alt This was the last one
        DB-->>GW: none pending
        GW->>N4J: CALL gds.leiden.write (entity projection)
        N4J-->>GW: Community assignments
        loop For each community
            GW->>LLM: Summarize community entities + relations
            LLM-->>GW: title + summary
            GW->>N4J: MERGE (:Community) + [:IN_COMMUNITY] / [:PARENT_OF]
        end
    else Others still running
        DB-->>GW: N pending
        Note over GW: Defer community rebuild to the last job
    end

    GW->>DB: UPDATE sources.graph_status → completed, entity_count = N
    GW->>DB: UPDATE graph_job → completed
```

### 5.7 Graph-Augmented Q&A *(Phase 8 — planned)*

Only the retrieval segment differs from §5.3. Generation, citation parsing, and verification are unchanged and abbreviated here.

```mermaid
sequenceDiagram
    actor User
    participant API as FastAPI
    participant RP as Retrieval Pipeline
    participant HS as Hybrid Search
    participant QD as Qdrant
    participant GR as GraphRetriever
    participant N4J as Neo4j
    participant RR as Reranker
    participant GS as Generation + Verification

    User->>API: "How does the reranker relate to the vector store in these papers?"
    API->>RP: retrieve(query, config.retrieval_mode = "hybrid")

    RP->>RP: Route: multi-hop phrasing → local/hybrid mode

    par Vector path (unchanged)
        RP->>HS: search(rewritten_queries)
        HS->>QD: Dense + sparse + RRF
        QD-->>HS: Vector candidates
        HS-->>RP: ScoredChunk[]
    and Graph path (new)
        RP->>GR: retrieve(query, notebook_id, graph_config)
        GR->>N4J: Resolve anchor entities\n(query terms + top vector chunk mentions)
        N4J-->>GR: [Reranker, Qdrant, HNSW]
        GR->>N4J: MATCH (a:Entity)-[:RELATED_TO*1..2]-(b:Entity)\nWHERE a.notebook_id = $nb
        N4J-->>GR: Subgraph + evidence_chunk_ids
        GR->>N4J: MATCH (c:Chunk) WHERE c.id IN $evidence_ids
        N4J-->>GR: Evidence chunks
        GR-->>RP: ScoredChunk[] (same type as vector path)
    end

    alt Neo4j unreachable or times out (>800ms)
        N4J--xGR: Error / timeout
        GR-->>RP: [] + logged warning
        Note over RP: Query proceeds on vector candidates alone
    end

    RP->>RP: RRF fusion (vector + graph, graph_weight)
    RP->>RR: rerank(query, fused_candidates, top_k=5)
    RR-->>RP: Top-5 chunks
    RP-->>API: RetrievalResult

    API-->>User: SSE event: graph_context\n{anchor_entities, hops_traversed, subgraph_chunk_ids}

    API->>GS: generate_answer(query, chunks, ...)
    Note over GS: Identical to §5.3 — generation and<br/>citation verification are unaware<br/>that a graph exists
    GS-->>API: Verified CitedAnswer
    API-->>User: SSE token / citation / done events
```

---

### 5.8 Authenticated Request & Admin Bypass (UC-11, UC-12)

Every sequence in this section is preceded by the exchange below. It is drawn once here rather than repeated in each diagram.

```mermaid
sequenceDiagram
    participant B as Browser<br/>(Firebase SDK)
    participant FB as Firebase Auth
    participant API as FastAPI<br/>api/auth.py
    participant V as IdentityVerifier
    participant PG as PostgreSQL

    Note over B,FB: Sign-in — the API is not involved
    B->>FB: signInWithPopup(GoogleAuthProvider)
    FB-->>B: ID token (RS256, ≤1h) + refresh token

    Note over B,PG: Every subsequent request
    B->>API: GET /notebooks/{id}<br/>Authorization: Bearer <token>
    API->>V: verify(token)
    V->>V: check signature vs cached public keys<br/>(no network call), iss, aud, exp
    V-->>API: VerifiedIdentity(sub, email, ...)

    API->>PG: SELECT * FROM users WHERE firebase_uid = sub
    alt unknown sub — first ever request
        PG-->>API: no row
        API->>PG: INSERT users ON CONFLICT DO UPDATE<br/>role = admin if email in bootstrap_admin_emails
        PG-->>API: user
    else known
        PG-->>API: user(role, is_active)
    end

    alt is_active = false
        API-->>B: 403 AUTH_ACCOUNT_DISABLED
    end

    API->>PG: SELECT * FROM notebooks WHERE id = :id
    alt notebook.user_id == user.id
        API-->>B: 200 NotebookDetail
    else user.role == 'admin'
        API->>PG: INSERT admin_actions(read_notebook, target_owner_id)
        API-->>B: 200 NotebookDetail
    else
        API-->>B: 404 NOTEBOOK_NOT_FOUND
    end
```

**The three branches at the bottom are the whole authorization model.** Owner is served; admin is served and recorded; everyone else is told the notebook does not exist. There is no fourth case, and no route handler re-implements this — it is one dependency, `owned_notebook`.

**Why the last branch is 404 and not 403:** a `403` would confirm the notebook exists, turning a UUID probe into an enumeration oracle. `403` appears exactly twice in this diagram, both times where there is nothing left to leak — a disabled account already knows its own state.

**Token expiry is not drawn** because it is not a failure. A `401 AUTH_TOKEN_EXPIRED` sends the SDK to refresh and the frontend replays the request once; the user sees nothing. It is a distinct code from `AUTH_INVALID_TOKEN` precisely so the frontend can tell "refresh and continue" from "you are signed out."

---

## 6. Activity Diagrams

### 6.1 Full Ingestion Process (Worker)

```mermaid
flowchart TD
    START([Worker dequeues ingest_source]) --> UPDATE_STATUS[Update source status → processing\nCOMMIT so the client sees it]
    UPDATE_STATUS --> DETECT{source_type}

    DETECT -->|PDF / Text| DOWNLOAD[Download storage_key\nfrom object storage → /tmp]
    DETECT -->|Web| METHOD{ingestion.fetch_method}
    METHOD -->|manual| F_MANUAL[httpx GET → HTML]
    METHOD -->|crawl4ai| F_C4A[Headless Chromium → Markdown]
    METHOD -->|jina| F_JINA[GET r.jina.ai/url → Markdown]
    F_MANUAL --> FETCH[Shared guards: timeout, redirect cap,\nsize cap, private-address refusal]
    F_C4A --> FETCH
    F_JINA --> FETCH
    FETCH --> ARCHIVE[PUT bytes → source.html or source.md\nUpdate storage_key + file_size_bytes + metadata_json\nfinal_url, title, content_type, fetch_method, fetched_at]
    ARCHIVE --> DOWNLOAD

    DOWNLOAD --> SELECT_LOADER{Select loader}
    SELECT_LOADER -->|PDF| PDF_LOAD[PdfLoader.load]
    SELECT_LOADER -->|Web| WEB_LOAD[WebLoader.load\nHTML → trafilatura\nMarkdown → its own headings]
    SELECT_LOADER -->|Text| TXT_LOAD[TextLoader.load\ndetect encoding]

    PDF_LOAD --> HAS_TABLES{Document has tables?}
    HAS_TABLES -->|Yes| COMPOSITE[CompositeChunker\nStructural + Table]
    HAS_TABLES -->|No| STRUCTURAL[StructuralChunker\nheading-aware]

    WEB_LOAD --> RECURSIVE[RecursiveChunker]
    TXT_LOAD --> RECURSIVE

    COMPOSITE --> ENRICH[Metadata Enrichment\nsource_id, chunk_index,\nsection_path, page_number, url]
    STRUCTURAL --> ENRICH
    RECURSIVE --> ENRICH

    ENRICH --> FILTER_SIZE{chunk.token_count\n≥ min_chunk_size?}
    FILTER_SIZE -->|No| DISCARD[Discard chunk]
    FILTER_SIZE -->|Yes| EMBED[Embed batch via Ollama\ndense vectors]

    EMBED --> SPARSE[Generate sparse vectors\nBM25/IDF]
    SPARSE --> UPSERT[Upsert to Qdrant\nwith payload metadata]

    UPSERT --> SUCCESS[Update source → processed\nSet chunk_count]
    SUCCESS --> CLEANUP[Delete temp file]
    CLEANUP --> DONE([Job complete])

    DOWNLOAD -->|Error| FAIL_HANDLER
    FETCH -->|Error| FAIL_HANDLER
    PDF_LOAD -->|Error| FAIL_HANDLER
    WEB_LOAD -->|Error| FAIL_HANDLER
    EMBED -->|Error| FAIL_HANDLER
    UPSERT -->|Error| FAIL_HANDLER

    FAIL_HANDLER[Handle Failure] --> RETRY_CHECK{job_try\n< queue.max_tries?}
    RETRY_CHECK -->|Yes| RETRY[Leave status = processing\nraise Retry defer = delay × job_try]
    RETRY_CHECK -->|No| DEAD[Set status → failed\nStore error_message\nRe-raise]

    RETRY --> START
    DEAD --> DONE
```
### 6.2 Retrieval Pipeline Process

```mermaid
flowchart TD
    START([User query received]) --> STRATEGY{Rewrite\nstrategy?}

    STRATEGY -->|HyDE| HYDE[Generate hypothetical\ndocument via LLM]
    STRATEGY -->|Multi-query| MULTI[Generate N query\nvariations via LLM]
    STRATEGY -->|None| PASSTHROUGH[Use original query as-is]

    HYDE --> QUERIES[rewritten_queries list]
    MULTI --> QUERIES
    PASSTHROUGH --> QUERIES

    QUERIES --> SEARCH_LOOP[For each query]

    SEARCH_LOOP --> EMBED_Q[Embed query → dense vector]
    EMBED_Q --> DENSE[Qdrant dense search\ncosine top-k]
    EMBED_Q --> SPARSE_Q[Qdrant sparse search\nBM25 top-k]

    DENSE --> RRF["RRF Fusion\nscore = Σ 1/(k + rank)"]
    SPARSE_Q --> RRF

    RRF --> COLLECT[Collect candidates]
    COLLECT --> MORE{More queries?}
    MORE -->|Yes| SEARCH_LOOP
    MORE -->|No| DEDUP[Deduplicate candidates\nacross queries]

    DEDUP --> COUNT_CHECK{Candidates\n> 0?}
    COUNT_CHECK -->|No| EMPTY_RESULT([Return empty\nRetrievalResult])

    COUNT_CHECK -->|Yes| RERANK_CHECK{Candidates\n> rerank_top_k?}
    RERANK_CHECK -->|No| SKIP_RERANK[Skip reranker\nuse RRF scores]
    RERANK_CHECK -->|Yes| RERANK[Cross-encoder rerank\nscore all candidates]

    RERANK --> TOPK[Take top-k by\nrerank score]
    SKIP_RERANK --> TOPK

    TOPK --> META_FILTER{Metadata\nfilters?}
    META_FILTER -->|Yes| FILTER[Apply source_type,\nsource_id filters]
    META_FILTER -->|No| RESULT

    FILTER --> RESULT([Return\nRetrievalResult])
```

### 6.3 Citation Verification Process

```mermaid
flowchart TD
    START([Receive CitedAnswer\nfrom LLM]) --> EXTRACT[Extract claim-chunk pairs\nfrom structured output]

    EXTRACT --> LOOP[For each citation]

    LOOP --> EMBED_CLAIM[Embed claim text]
    EMBED_CLAIM --> GET_CHUNK[Get chunk embedding\nfrom Qdrant or cache]
    GET_CHUNK --> SIMILARITY[Compute cosine similarity\nclaim_vec · chunk_vec]

    SIMILARITY --> THRESHOLD{similarity ≥ 0.75?}
    THRESHOLD -->|Yes| VERIFIED[Mark citation\nverified: true\nconfidence: similarity]
    THRESHOLD -->|No| UNVERIFIED[Mark citation\nverified: false\nconfidence: similarity]

    VERIFIED --> NEXT{More citations?}
    UNVERIFIED --> NEXT

    NEXT -->|Yes| LOOP
    NEXT -->|No| FILTER_CHECK{Any unverified\ncitations?}

    FILTER_CHECK -->|No| RETURN([Return CitedAnswer\nall verified])
    FILTER_CHECK -->|Yes| HANDLE[Keep unverified claims\nwith visual flag\nfor transparency]
    HANDLE --> RETURN
```

### 6.4 Entity Extraction & Resolution *(Phase 8 — planned)*

```mermaid
flowchart TD
    START([Graph worker dequeues job]) --> ENABLED{notebook.graph_enabled?}
    ENABLED -->|No| SKIP([Exit — nothing to do])
    ENABLED -->|Yes| STATUS[graph_status → processing]

    STATUS --> SCROLL[Scroll chunks for source\nfrom Qdrant]
    SCROLL --> BATCH[Batch chunks\ndefault 5 per LLM call]

    BATCH --> EXTRACT[LLM structured extraction\nentities + relations]
    EXTRACT --> EVIDENCE{Relation has\nevidence_chunk_ids?}
    EVIDENCE -->|No| DROP[Drop relation\nungrounded facts never stored]
    EVIDENCE -->|Yes| KEEP[Keep relation]

    DROP --> MORE_BATCH
    KEEP --> MORE_BATCH{More batches?}
    MORE_BATCH -->|Yes| BATCH
    MORE_BATCH -->|No| NORMALIZE[Normalize entity names\nlowercase, strip punctuation,\nexpand known abbreviations]

    NORMALIZE --> EXACT{Exact match on\nnotebook_id + type +\nnormalized_name?}
    EXACT -->|Yes| REUSE[Reuse existing node\nappend alias if new surface form]
    EXACT -->|No| EMBED_NAME[Embed entity name + description]

    EMBED_NAME --> SIM[Compare against existing\nentities of the same type]
    SIM --> THRESH{similarity ≥ 0.92?}
    THRESH -->|Yes| MERGE_E[Merge into canonical entity\nappend alias]
    THRESH -->|Borderline 0.85-0.92\nAND llm_adjudication on| JUDGE[LLM: same entity?]
    THRESH -->|Borderline 0.85-0.92\nadjudication off| GATE["HUMAN GATE\n1. default: do NOT merge\n2. INSERT review_tasks\n   entity_merge + resume_entry\n3. continue to END"]
    THRESH -->|No| NEW_E[Create new canonical entity\nid = uuid5 notebook:type:name]

    JUDGE -->|Same| MERGE_E
    JUDGE -->|Different| NEW_E
    JUDGE -->|Unsure| GATE
    GATE --> NEW_E

    REUSE --> WRITE
    MERGE_E --> WRITE
    NEW_E --> WRITE[MERGE into Neo4j\nnodes, MENTIONS, RELATED_TO]

    WRITE --> LAST{Last pending graph job\nfor this notebook?}
    LAST -->|No| DONE_SRC[graph_status → completed\nset entity_count]
    LAST -->|Yes| LEIDEN[GDS Leiden community detection\nover entity projection]

    LEIDEN --> SUMM[LLM summarizes each community\ntitle + summary]
    SUMM --> HIER[Write Community nodes\n+ IN_COMMUNITY / PARENT_OF]
    HIER --> DONE_SRC

    DONE_SRC --> DONE([Job complete])

    EXTRACT -->|Error| FAIL[graph_status → failed\nstore error_message]
    WRITE -->|Neo4j error| FAIL
    FAIL --> NOTE[sources.status stays processed\nvector search unaffected]
    NOTE --> RETRY{retry_count\n< max_retries?}
    RETRY -->|Yes| BACKOFF[ARQ retries with backoff]
    RETRY -->|No| DEAD[Mark graph job dead\nsource excluded from graph]
    BACKOFF --> START
    DEAD --> DONE
```

Two design choices are visible in this diagram and worth stating explicitly:

**Ungrounded relations are dropped, not stored with low confidence.** A relation the extractor cannot tie to specific chunk IDs has no path back to verbatim text, so it could never survive citation verification anyway. Storing it would only pollute traversal results.

**Community detection is deferred to the last job of a notebook.** Leiden over a partial graph produces communities that are invalidated by the next source anyway, and community summarization is an LLM cost per community — running it per source would multiply that cost by the source count for no benefit.

**The human gate does not interrupt the build.** The `HUMAN GATE` node applies the conservative default — treat the pair as distinct entities, which is why it flows into `NEW_E` like any other non-match — records an `entity_merge` task, and lets the job run to `DONE`. A notebook whose queue is never opened produces exactly the graph it produces today. A curator who later judges the pair identical triggers a separate, narrowly scoped merge run (§6.5). Over-merging is the unrecoverable direction (`architecture.md` §5.5), so defaulting toward a split graph is what makes deferring the decision safe.


### 6.5 Human Gate & Corrective Run *(Phase 9c — planned)*

The generic control flow every gate follows, drawn once so the specific gates (§6.4's ambiguous-merge band, ingestion retry) do not each restate it. Note that the diagram contains two independent runs separated by an unbounded wait, and that the first one completes.

```mermaid
flowchart TD
    subgraph RUN1["Run 1 — the gated pipeline (completes, always)"]
        START([Pipeline running]) --> DECIDE{Decision the system\nmay not make alone?}
        DECIDE -->|No| CONTINUE[Continue pipeline]
        DECIDE -->|Yes| DEFAULT["Apply safe default\nto pipeline state"]
        DEFAULT --> RECORD["INSERT review_tasks\npayload_json + payload_version\n+ resume_entry, status = open"]
        RECORD --> ENDNODE([END])
        CONTINUE --> ENDNODE
        ENDNODE --> RESULT[/"Result returned:\ncomplete and usable"/]
    end

    RECORD -.->|"row visible in queue"| WAIT{{"Unbounded wait\nminutes, days, or forever"}}

    WAIT -->|"never reviewed"| NOOP([Default stands\nsystem already correct])
    WAIT -->|"curator decides"| RESOLVE["POST /review/tasks/{id}/resolve"]

    RESOLVE --> CAS{"UPDATE ... WHERE status = 'open'\nrows affected = 1?"}
    CAS -->|No — already resolved| IGNORE([202, no job enqueued\nidempotent])
    CAS -->|Yes| WRITE_RES[Write resolution_json\nstatus → resolved]
    WRITE_RES --> KIND{Corrective\nor label-only?}
    KIND -->|Label-only| LABEL([Label stored for calibration\nno runtime change])
    KIND -->|Corrective| ENQUEUE[Enqueue ARQ corrective job]

    ENQUEUE --> R202[/"202 returned:\nrecorded, not yet applied"/]

    subgraph RUN2["Run 2 — the corrective run (worker, later)"]
        ENQUEUE --> VER{"payload_version\nrecognized?"}
        VER -->|No| EXPIRE([status → expired\nnever reinterpret])
        VER -->|Yes| REBUILD["Rebuild initial state from\npayload_json + resolution_json"]
        REBUILD --> INVOKE["graph.ainvoke\nentered at resume_entry"]
        INVOKE --> APPLIED([Decision applied\nto stored state])
        INVOKE -->|Error| ARQ[ARQ retry with backoff\ndefault remains in force]
    end
```

Three properties are worth reading off this diagram, because each one is a bug that a checkpointer-based design invites:

**Run 1 always finishes.** There is no path from `DECIDE` that leaves a run suspended. Whatever the human does or fails to do, the pipeline that hit the gate produced a complete result and released its worker.

**The wait is unbounded and that is fine.** The `never reviewed` branch terminates in a correct state, so queue depth is an efficiency metric rather than a correctness one (`hitl.md` §10).

**The corrective run is a first-class run, not a continuation.** It re-enters at `resume_entry` and rebuilds its state from domain facts, which is why work between `resume_entry` and the gate is repeated (`hitl.md` §6.6) and why a graph refactor cannot strand an open row.

---

## 7. Class Diagrams

### 7.1 RAG Engine Core Domain

```mermaid
classDiagram
    class Chunk {
        +str chunk_id
        +str source_id
        +str source_type
        +int chunk_index
        +str text
        +str section_path
        +int page_number
        +str url
        +int char_start
        +int char_end
        +int token_count
    }

    class ScoredChunk {
        +Chunk chunk
        +float dense_score
        +float sparse_score
        +float rrf_score
        +float rerank_score
    }

    class LoadedDocument {
        +UUID source_id
        +list~ContentBlock~ blocks
        +str title
        +int page_count
        +list~str~ warnings
        +bool has_tables()
    }

    class ContentBlock {
        +str text
        +BlockType block_type
        +int page_number
        +list~str~ section_path
        +int heading_level
    }

    class SourceMetadata {
        +UUID source_id
        +str source_type
        +str filename
        +str url
    }

    class FetchedPage {
        +str url
        +bytes content
        +str content_type
        +WebLoaderMethod method
    }

    class WebLoaderMethod {
        <<enumeration>>
        MANUAL
        CRAWL4AI
        JINA
    }

    class ChunkConfig {
        +int chunk_size
        +int chunk_overlap
        +int min_chunk_size
        +str tokenizer
    }

    class RetrievalConfig {
        +str rewrite_strategy
        +int multi_query_count
        +int dense_top_k
        +int sparse_top_k
        +int rrf_k
        +int rerank_top_k
        +str rerank_model
        +float score_threshold
    }

    class RetrievalResult {
        +list~ScoredChunk~ chunks
        +str original_query
        +list~str~ rewritten_queries
        +int total_candidates
        +int retrieval_time_ms
    }

    class Citation {
        +str claim
        +list~str~ source_chunk_ids
        +list~str~ source_ids
        +float confidence
        +bool verified
    }

    class CitedAnswer {
        +str answer_text
        +list~Citation~ citations
        +list~ScoredChunk~ chunks_used
        +str model_name
        +int generation_time_ms
    }

    class IngestionResult {
        +int chunk_count
        +int duration_ms
        +list~str~ warnings
    }

    LoadedDocument --> "1..*" TextBlock
    LoadedDocument --> "1" SourceMetadata
    ScoredChunk --> "1" Chunk
    CitedAnswer --> "1..*" Citation
    CitedAnswer --> "1..*" ScoredChunk
    RetrievalResult --> "0..*" ScoredChunk
```

### 7.2 RAG Service Layer

```mermaid
classDiagram
    class LoaderProtocol {
        <<interface>>
        +load(file_path, metadata) LoadedDocument
    }

    class PdfLoader {
        +load(file_path, metadata) LoadedDocument
    }

    class WebLoader {
        +fetch(url, method) FetchedPage
        +load(file_path, metadata) LoadedDocument
        -_fetch_manual(url) FetchedPage
        -_fetch_crawl4ai(url) FetchedPage
        -_fetch_jina(url) FetchedPage
    }

    WebLoader ..> WebLoaderMethod

    class TextLoader {
        +load(file_path, metadata) LoadedDocument
    }

    class ChunkerProtocol {
        <<interface>>
        +chunk(document, config) list~Chunk~
    }

    class StructuralChunker {
        +chunk(document, config) list~Chunk~
    }

    class RecursiveChunker {
        +chunk(document, config) list~Chunk~
    }

    class TableChunker {
        +chunk(document, config) list~Chunk~
    }

    class SemanticChunker {
        +chunk(document, config) list~Chunk~
    }

    class CompositeChunker {
        +list~ChunkerProtocol~ chunkers
        +chunk(document, config) list~Chunk~
    }

    class RerankerProtocol {
        <<interface>>
        +rerank(query, chunks, top_k) list~ScoredChunk~
    }

    class CohereReranker {
        +rerank(query, chunks, top_k) list~ScoredChunk~
    }

    class BGEReranker {
        +rerank(query, chunks, top_k) list~ScoredChunk~
    }

    class EmbeddingService {
        -str model_name
        -str ollama_url
        +embed(text) list~float~
        +embed_batch(texts) list~list~float~~
    }

    class IngestionService {
        -EmbeddingService embedding_service
        -QdrantVectorStore vector_store
        +ingest(file_path, metadata, config) IngestionResult
        -_select_loader(source_type) LoaderProtocol
        -_select_chunker(source_type, doc) ChunkerProtocol
    }

    class RetrievalPipeline {
        -QueryRewriter rewriter
        -HybridSearch search
        -RerankerProtocol reranker
        +retrieve(query, collection, config) RetrievalResult
    }

    class GenerationService {
        -LLMClient llm
        -CitationVerifier verifier
        +generate_answer(query, chunks, history, stream) CitedAnswer
        +generate_summary(chunks, stream) CitedAnswer
    }

    class LLMClient {
        -BaseChatModel model
        -str provider
        -str model_name
        -UsageSink sink
        +invoke(operation, messages, attempt) AIMessage
        -_emit(operation, usage, t0, attempt, error) void
    }

    class UsageSink {
        <<interface>>
        +record(usage) void
    }

    class ListUsageSink {
        +list~LLMUsage~ records
        +record(usage) void
    }

    class CitationVerifier {
        -EmbeddingService embedding_service
        -float similarity_threshold
        +verify(answer) CitedAnswer
    }

    LoaderProtocol <|.. PdfLoader
    LoaderProtocol <|.. WebLoader
    LoaderProtocol <|.. TextLoader

    ChunkerProtocol <|.. StructuralChunker
    ChunkerProtocol <|.. RecursiveChunker
    ChunkerProtocol <|.. TableChunker
    ChunkerProtocol <|.. SemanticChunker
    CompositeChunker --> "1..*" ChunkerProtocol

    RerankerProtocol <|.. CohereReranker
    RerankerProtocol <|.. BGEReranker

    IngestionService --> EmbeddingService
    IngestionService --> LoaderProtocol
    IngestionService --> ChunkerProtocol

    RetrievalPipeline --> EmbeddingService
    RetrievalPipeline --> RerankerProtocol

    GenerationService --> CitationVerifier
    CitationVerifier --> EmbeddingService

    UsageSink <|.. ListUsageSink
    LLMClient --> UsageSink
    GenerationService --> LLMClient
    RetrievalPipeline --> LLMClient
```

`LLMClient` is the only class in the diagram that talks to a provider. `GenerationService` and `RetrievalPipeline` (via `QueryRewriter`) reach a model exclusively through it, which is what makes cost coverage complete without per-call-site bookkeeping. The arrow it does **not** have is the interesting one: nothing runs from `LLMClient` to the database. It writes to a `UsageSink` and stops there; persisting the records is the caller's job (`architecture.md` §8.3).

### 7.3 Infrastructure & API Layer

```mermaid
classDiagram
    class ObjectStorage {
        -StorageSettings settings
        -BaseClient client
        +connect() void
        +close() void
        +ping() bool
        +key_for(notebook_id, source_id, filename)$ str
        +prefix_for(notebook_id, source_id)$ str
        +put(key, data, content_type) void
        +get(key) bytes
        +download(key, dest) void
        +exists(key) bool
        +delete(key) void
        +delete_prefix(prefix) int
        +presigned_url(key) str
    }

    note for ObjectStorage "One boto3 class, not three backends: MinIO and S3 speak the same protocol, so the difference is an endpoint setting rather than a subclass."

    class IngestionWorker {
        +ingest_source(ctx, source_id) void
        -_fetch_and_archive(storage, source) Path
        -_download_to_temp(storage, storage_key) Path
    }

    IngestionWorker --> ObjectStorage
    IngestionWorker --> IngestionService

    class NotebookRouter {
        +create_notebook(request) Notebook
        +list_notebooks() list~Notebook~
        +get_notebook(id) NotebookDetail
        +delete_notebook(id) void
    }

    class SourceRouter {
        +upload_source(notebook_id, file) SourceUploadResponse
        +add_url(notebook_id, request) SourceUploadResponse
        +list_sources(notebook_id) Page~SourceResponse~
        +get_source(id) SourceResponse
        +download_source(id) RedirectResponse
        +delete_source(id) void
        +retry_source(id) SourceUploadResponse
    }

    class ChatRouter {
        +chat(notebook_id, request) SSEResponse
        +list_sessions(notebook_id) list~ChatSession~
        +get_messages(session_id) list~ChatMessage~
    }

    class IdentityVerifier {
        <<interface>>
        +verify(token) VerifiedIdentity
    }

    class FirebaseIdentityVerifier {
        -str project_id
        -CertCache cert_cache
        +verify(token) VerifiedIdentity
        -_check_claims(payload) void
    }

    class DevIdentityVerifier {
        +verify(token) VerifiedIdentity
    }

    IdentityVerifier <|.. FirebaseIdentityVerifier
    IdentityVerifier <|.. DevIdentityVerifier

    class AuthDependencies {
        +current_user(request, db) User
        +require_admin(user) User
        +owned_notebook(id, user, db) Notebook
        -_provision(db, identity) User
        -_audit(db, admin, action, target) void
    }

    AuthDependencies --> IdentityVerifier
    NotebookRouter --> AuthDependencies
    SourceRouter --> AuthDependencies
    ChatRouter --> AuthDependencies
    AdminRouter --> AuthDependencies

    class AdminRouter {
        +list_users(query) list~AdminUser~
        +update_user(id, request) AdminUser
        +list_notebooks(query) list~AdminNotebook~
        +usage(group_by, window) AdminUsageReport
        +audit(query) list~AdminAction~
    }
```

`IdentityVerifier` sits beside `ObjectStorageProtocol` in this diagram on purpose: both are structural protocols with a cloud implementation and a local one, and in both cases the local implementation exists so tests need no account, no credentials, and no network.

`AuthDependencies` is the one class every router depends on, and the arrows only point one way. Nothing in it knows what a notebook is *for*, and nothing in a router knows what a role is — which is what keeps a permission rule from being restated, slightly differently, in each of the four routers.

### 7.4 Graph Layer *(Phase 8 — planned)*

```mermaid
classDiagram
    class Entity {
        +str id
        +str name
        +str normalized_name
        +str entity_type
        +str description
        +list~str~ aliases
        +str notebook_id
    }

    class Relation {
        +str source_entity_id
        +str target_entity_id
        +str relation_type
        +str description
        +float confidence
        +list~str~ evidence_chunk_ids
    }

    class ExtractionResult {
        +list~Entity~ entities
        +list~Relation~ relations
        +int chunks_processed
        +int tokens_used
    }

    class ResolvedEntity {
        +Entity canonical
        +list~str~ merged_from_ids
        +bool is_new
    }

    class Community {
        +str id
        +int level
        +str title
        +str summary
        +int entity_count
        +list~str~ entity_ids
    }

    class Subgraph {
        +list~Entity~ nodes
        +list~Relation~ edges
        +list~Community~ communities
        +bool truncated
    }

    class GraphRetrievalConfig {
        +str mode
        +int hops
        +int max_entities
        +int max_chunks
        +int community_level
        +float graph_weight
    }

    class GraphExtractor {
        -BaseChatModel llm
        -list~str~ entity_types
        -int batch_size
        +extract(chunks) ExtractionResult
        -_drop_ungrounded(relations) list~Relation~
    }

    class EntityResolver {
        -EmbeddingService embedding_service
        -GraphStoreProtocol graph_store
        -float merge_threshold
        +resolve(entities, notebook_id) list~ResolvedEntity~
        -_normalize(name) str
    }

    class GraphStoreProtocol {
        <<interface>>
        +upsert_chunks(notebook_id, source_id, chunks) void
        +upsert_entities(notebook_id, entities) void
        +upsert_relations(notebook_id, relations) void
        +neighborhood(notebook_id, entity_ids, hops, limit) Subgraph
        +communities(notebook_id, level) list~Community~
        +delete_source(notebook_id, source_id) void
    }

    class Neo4jGraphStore {
        -AsyncDriver driver
        -str database
        +upsert_chunks(...) void
        +upsert_entities(...) void
        +upsert_relations(...) void
        +neighborhood(...) Subgraph
        +communities(...) list~Community~
        +delete_source(...) void
        -_ensure_constraints() void
    }

    class CommunityBuilder {
        -GraphStoreProtocol graph_store
        -BaseChatModel llm
        +rebuild(notebook_id, levels) list~Community~
        -_run_leiden(notebook_id) dict
        -_summarize(community) Community
    }

    class GraphRetriever {
        -GraphStoreProtocol graph_store
        -EntityResolver resolver
        +retrieve(query, notebook_id, config) list~ScoredChunk~
        -_local(query, notebook_id, config) list~ScoredChunk~
        -_global(query, notebook_id, config) list~ScoredChunk~
        -_hybrid(query, notebook_id, config) list~ScoredChunk~
    }

    GraphStoreProtocol <|.. Neo4jGraphStore
    GraphExtractor --> ExtractionResult
    ExtractionResult --> "0..*" Entity
    ExtractionResult --> "0..*" Relation
    EntityResolver --> ResolvedEntity
    ResolvedEntity --> "1" Entity
    EntityResolver --> GraphStoreProtocol
    CommunityBuilder --> GraphStoreProtocol
    CommunityBuilder --> "0..*" Community
    GraphRetriever --> GraphStoreProtocol
    GraphRetriever --> EntityResolver
    GraphRetriever --> GraphRetrievalConfig
    GraphRetriever ..> Subgraph
    Subgraph --> "0..*" Entity
    Subgraph --> "0..*" Relation
```

**Integration point with the existing design (§7.2):** `RetrievalPipeline` gains one optional dependency — `GraphRetriever | None` — and `RetrievalConfig` gains `retrieval_mode` plus a nested `GraphRetrievalConfig`. `GraphRetriever.retrieve()` returns `list[ScoredChunk]`, the same type `HybridSearch` produces, which is why nothing downstream of fusion changes.

```mermaid
classDiagram
    class RetrievalPipeline {
        -QueryRewriter rewriter
        -HybridSearch search
        -RerankerProtocol reranker
        -GraphRetriever graph_retriever
        +retrieve(query, collection, config) RetrievalResult
    }

    class RetrievalConfig {
        +str rewrite_strategy
        +int rerank_top_k
        +str retrieval_mode
        +GraphRetrievalConfig graph
    }

    class GraphRetriever {
        +retrieve(query, notebook_id, config) list~ScoredChunk~
    }

    RetrievalPipeline --> "0..1" GraphRetriever : optional, Phase 8
    RetrievalPipeline --> RetrievalConfig
    RetrievalConfig --> "0..1" GraphRetrievalConfig
```

---

## 8. Entity Relationship Diagram

```mermaid
erDiagram
    USER ||--o{ NOTEBOOK : owns
    USER ||--o{ LLM_CALL : "spend by"
    USER ||--o{ ADMIN_ACTION : "performed"
    USER ||--o{ ADMIN_ACTION : "targeted by"
    NOTEBOOK ||--o{ SOURCE : contains
    NOTEBOOK ||--o{ CHAT_SESSION : has
    SOURCE ||--o{ INGESTION_JOB : triggers
    SOURCE ||--o{ GRAPH_JOB : "triggers (P8)"
    CHAT_SESSION ||--o{ CHAT_MESSAGE : contains
    CHAT_MESSAGE ||--o{ CHAT_CITATION : cites
    CHAT_CITATION ||--o{ CHAT_CITATION_CHUNK : "rests on"
    SOURCE ||--o{ CHAT_CITATION_CHUNK : "is cited by"
    NOTEBOOK ||--o{ LLM_CALL : "billed to"
    CHAT_MESSAGE ||--o{ LLM_CALL : "produced by"
    INGESTION_JOB ||--o{ LLM_CALL : "produced by"

    USER {
        uuid id PK
        varchar firebase_uid UK "Firebase sub claim"
        varchar email UK
        varchar display_name
        varchar photo_url
        jsonb auth_providers "google.com, github.com — observability only"
        enum role "user | admin"
        bool is_active "immediate local kill switch"
        timestamp last_seen_at "throttled write"
        timestamp created_at
        timestamp updated_at
    }

    ADMIN_ACTION {
        uuid id PK
        uuid admin_user_id FK "NOT NULL, ON DELETE RESTRICT"
        varchar action "read_notebook | delete_notebook | change_role | ..."
        varchar target_type "user | notebook | source | chat_session"
        uuid target_id "deliberately NOT a FK"
        uuid target_owner_id FK "nullable, SET NULL"
        jsonb detail_json
        timestamp created_at
    }

    NOTEBOOK {
        uuid id PK
        uuid user_id FK "NOT NULL — the only ownership column"
        varchar name
        text description
        bool graph_enabled "P8, default false"
        timestamp created_at
        timestamp updated_at
    }

    SOURCE {
        uuid id PK
        uuid notebook_id FK
        varchar filename "upload: original name — web: the URL as submitted"
        enum source_type "pdf | web | text"
        varchar content_hash "upload: SHA-256 of bytes — web: SHA-256 of normalized URL (D23)"
        bigint file_size_bytes "web: 0 until the worker fetches"
        varchar storage_key "web: {notebook_id}/{source_id}/source.html, written by the worker"
        enum status "pending | processing | processed | failed"
        text error_message
        int chunk_count "NOT NULL, 0 until processed"
        jsonb metadata_json "web: url, final_url, title, content_type, fetched_at, content_sha256"
        enum graph_status "P8: not_started | pending | processing | completed | failed"
        int entity_count "P8"
        timestamp created_at
        timestamp updated_at
    }

    GRAPH_JOB {
        uuid id PK
        uuid source_id FK
        enum status "queued | running | completed | failed | dead"
        int retry_count
        int max_retries
        int entities_extracted
        int relations_extracted
        text error_message
        timestamp queued_at
        timestamp started_at
        timestamp completed_at
    }

    INGESTION_JOB {
        uuid id PK
        uuid source_id FK
        enum status "queued | running | completed | failed | dead"
        int retry_count
        int max_retries
        text error_message
        timestamp queued_at
        timestamp started_at
        timestamp completed_at
    }

    CHAT_SESSION {
        uuid id PK
        uuid notebook_id FK
        varchar title
        timestamp created_at
    }

    CHAT_MESSAGE {
        uuid id PK
        uuid session_id FK
        int position "order within the session"
        enum role "user | assistant"
        text content
        jsonb retrieved_chunks_json
        varchar model_name
        timestamp created_at
    }

    CHAT_CITATION {
        uuid id PK
        uuid message_id FK
        int ordinal "the [1] marker"
        text claim
        float confidence
        bool verified
    }

    CHAT_CITATION_CHUNK {
        uuid id PK
        uuid citation_id FK
        uuid chunk_id "Qdrant point, no FK"
        uuid source_id FK "nullable, SET NULL"
    }

    LLM_CALL {
        uuid id PK
        uuid user_id FK "nullable, SET NULL"
        uuid notebook_id FK "nullable, SET NULL"
        uuid message_id FK "nullable"
        uuid job_id FK "nullable"
        varchar operation "query_rewrite | hyde | generate | summarize | deep_search | graph_extract | judge"
        varchar provider
        varchar model
        int input_tokens
        int output_tokens
        int cached_input_tokens
        numeric cost_usd "nullable: model not priced"
        varchar pricing_version
        int latency_ms
        enum status "ok | error"
        varchar error_type
        smallint attempt
        timestamp created_at
    }
```

**`USER` is the only table with no parent.** Everything a person can own hangs off `NOTEBOOK.user_id`, and nothing else in the schema carries an owner — `SOURCE`, `CHAT_SESSION`, `INGESTION_JOB` and the Phase 8 graph are all reached through a notebook, so they inherit its ownership rather than restating it. That is why authentication added one foreign key instead of one per table.

`ADMIN_ACTION` points at `USER` twice, for the two questions the log is asked: *what did this admin do* and *who had their data touched*. The two edges have deliberately different delete behavior. `admin_user_id` is `ON DELETE RESTRICT`, so an account cannot be deleted out of its own trail; `target_owner_id` is `ON DELETE SET NULL`, so a departing user can be erased without destroying the record that they were once accessed. `target_id` is not a foreign key at all — the most important row in an audit log is often the one describing something that no longer exists.

All four foreign keys on `LLM_CALL` are nullable, and that is the point: a call made by the eval harness has no notebook, a query-rewrite call has no message yet when it happens, and a worker call has no message at all. The row records the spend regardless; the links are context where context exists. `notebook_id` is `ON DELETE SET NULL` rather than cascade — deleting a notebook must not erase the money already spent on it.

`GRAPH_JOB` intentionally mirrors `INGESTION_JOB` field for field. The two job types have identical lifecycles, so they share retry semantics, status enums, and observability code — only the task function differs.

### 8.1 Neo4j Property Graph Model *(Phase 8 — planned)*

The relational model above stores *application state*. The property graph below stores *derived knowledge*. Nothing here is authoritative: `:Notebook`, `:Source`, and `:Chunk` mirror IDs that already exist in PostgreSQL and Qdrant, and `:Entity` / `:Community` are LLM-derived and rebuildable.

```mermaid
graph TB
    NB["(:Notebook)<br/>id, name"]
    SRC["(:Source)<br/>id, filename, source_type, url"]
    CHK["(:Chunk)<br/>id ← Qdrant point ID<br/>chunk_index, text,<br/>section_path, page_number"]
    CHK2["(:Chunk)<br/>next in reading order"]
    ENT["(:Entity:Technology)<br/>id, name, normalized_name,<br/>description, aliases[]"]
    ENT2["(:Entity:Concept)<br/>id, name, ..."]
    COM["(:Community)<br/>id, level, title,<br/>summary, entity_count"]
    COM2["(:Community)<br/>level - 1, coarser"]

    NB -->|":HAS_SOURCE"| SRC
    SRC -->|":HAS_CHUNK"| CHK
    CHK -->|":NEXT"| CHK2
    CHK -->|":MENTIONS<br/>count, confidence"| ENT
    CHK2 -->|":MENTIONS"| ENT2
    ENT -->|":RELATED_TO<br/>type, description,<br/>confidence,<br/>evidence_chunk_ids[]"| ENT2
    ENT -->|":IN_COMMUNITY"| COM
    ENT2 -->|":IN_COMMUNITY"| COM
    COM2 -->|":PARENT_OF"| COM
```

**The two edges that carry the whole grounding argument:**

`(:Chunk)-[:MENTIONS]->(:Entity)` is how an entity-centric query gets back to text. `(:Entity)-[:RELATED_TO {evidence_chunk_ids}]->(:Entity)` is how a *traversed* relation gets back to text — without that property, a multi-hop answer would be asserting a connection the system cannot show the user. Every traversal result is converted to chunks before it leaves `GraphRetriever`.

**ID correspondence across the three stores:**

| Concept | PostgreSQL | Qdrant | Neo4j |
|---|---|---|---|
| Notebook | `notebooks.id` | collection name `notebook_{id}` | `(:Notebook {id})` |
| Source | `sources.id` | `payload.source_id` | `(:Source {id})` |
| Chunk | — | point ID = `uuid5(source_id + chunk_index)` | `(:Chunk {id})` — **same UUID** |
| Entity | — | — | `(:Entity {id})` = `uuid5(notebook:type:normalized_name)` |

The shared chunk UUID is the join key that makes the whole design work: graph traversal yields chunk IDs, those IDs resolve directly against Qdrant payloads and against citation records, and no translation table is needed anywhere.

---

## 9. Component Diagram

```mermaid
graph TB
    subgraph Client Layer
        REACT[React Frontend<br/>Notebook UI · Chat · Sources]
    end

    subgraph API Layer
        FASTAPI[FastAPI Application]
        NR[Notebook Routes]
        SR[Source Routes]
        CR[Chat Routes]
        SUMR[Summary Routes]
        DSR[Deep Search Routes]
        DEP[Dependencies.py<br/>DI Container]
    end

    subgraph Worker Layer
        ARQ_W[ARQ Worker Process]
        IW[Ingestion Worker]
        GW[Graph Worker — P8]
    end

    subgraph RAG Engine
        IS[Ingestion Service]
        RP[Retrieval Pipeline]
        GS[Generation Service]

        subgraph Ingestion
            PL[PDF Loader]
            WL[Web Loader]
            TL[Text Loader]
            SC[Structural Chunker]
            RC[Recursive Chunker]
            TC[Table Chunker]
        end

        subgraph Retrieval
            QR[Query Rewriter]
            HS[Hybrid Search]
            RR[Reranker]
            ES[Embedding Service]
        end

        subgraph Generation
            CV[Citation Verifier]
            SUM[Summarizer]
            PROMPTS[Prompt Templates]
        end

        subgraph GRAPH_P8["Graph (Phase 8 · Planned)"]
            GEX[Graph Extractor]
            GRES[Entity Resolver]
            GSTORE[Neo4j Graph Store]
            GCOM[Community Builder]
            GRET[Graph Retriever]
        end
    end

    subgraph Infrastructure
        PG[(PostgreSQL)]
        QD[(Qdrant)]
        REDIS[(Redis)]
        MINIO[(MinIO / S3)]
        OLLAMA[Ollama]
        LLM_API[LLM API<br/>OpenAI / Anthropic]
        COHERE[Cohere Rerank]
        NEO[(Neo4j — P8)]
    end

    REACT -->|REST + SSE| FASTAPI
    FASTAPI --> NR & SR & CR & SUMR & DSR
    NR & SR & CR & SUMR & DSR --> DEP
    DEP -->|inject| RP & GS

    SR -->|enqueue| REDIS
    REDIS -->|dequeue| ARQ_W
    ARQ_W --> IW
    IW --> IS

    IS --> PL & WL & TL
    IS --> SC & RC & TC
    IS --> ES

    RP --> QR & HS & RR & ES
    GS --> CV & SUM & PROMPTS
    CV --> ES

    IS & HS -->|vectors| QD
    ES -->|embed| OLLAMA
    QR & GS -->|generate| LLM_API
    RR -->|rerank| COHERE
    IW -->|files| MINIO
    SR & IW & CR -->|state| PG

    REDIS -.->|graph queue| GW
    GW -.-> GEX & GRES & GCOM
    GEX -.->|extract| LLM_API
    GCOM -.->|summarize| LLM_API
    GRES -.->|embed names| ES
    GEX & GRES & GCOM & GRET -.-> GSTORE
    GSTORE -.->|Cypher / Bolt| NEO
    GW -.->|chunks| QD
    GW -.->|graph_status| PG
    RP -.->|optional candidates| GRET
    DSR2[Graph Routes — P8] -.-> GRET
    FASTAPI -.-> DSR2

    style GW stroke-dasharray: 5 5
    style NEO stroke-dasharray: 5 5
    style DSR2 stroke-dasharray: 5 5
```

Dashed edges are Phase 8. The one that matters architecturally is `RP -.-> GRET`: the graph enters the system as an *optional candidate source hanging off the existing retrieval pipeline*, not as a parallel pipeline. Everything downstream of RRF fusion — reranking, generation, verification, persistence — is untouched.

---

## 10. Deployment Diagram

```mermaid
graph TB
    subgraph Development Machine
        subgraph Docker Compose
            PG_C[PostgreSQL 16<br/>:5432]
            REDIS_C[Redis 7<br/>:6379]
            QD_C[Qdrant v1.12<br/>:6333 / :6334]
            MINIO_C[MinIO<br/>:9000 / :9001]
            OLLAMA_C[Ollama<br/>:11434<br/>GPU passthrough]
            NEO_C[Neo4j 5 Community — P8<br/>:7474 browser / :7687 bolt<br/>APOC + GDS plugins]
            API_C[API Container<br/>uvicorn :8000]
            WORKER_C[Worker Container<br/>arq: ingestion + graph queues]
        end

        VITE[Vite Dev Server<br/>:5173]
    end

    subgraph External APIs
        OPENAI[OpenAI API]
        COHERE_API[Cohere API]
    end

    VITE -->|proxy /api| API_C
    API_C --> PG_C & REDIS_C & QD_C & MINIO_C
    API_C --> OLLAMA_C & OPENAI
    WORKER_C --> PG_C & REDIS_C & QD_C & MINIO_C & OLLAMA_C
    API_C -->|rerank| COHERE_API

    API_C -.->|read: traversal| NEO_C
    WORKER_C -.->|write: MERGE + GDS| NEO_C

    style NEO_C stroke-dasharray: 5 5
```

**Deployment notes for Phase 8:** Neo4j needs ~2GB heap for a portfolio-scale graph, which is the largest single memory addition to the compose stack. The graph worker runs in the *same* container as the ingestion worker but consumes a separate ARQ queue with lower concurrency, so extraction never starves the ingestion path the user is actively waiting on. In production, Neo4j is the one service that can be swapped for a managed instance (AuraDB) by changing `neo4j_uri` alone.

---

## 11. Process Flow: End-to-End User Journey

```mermaid
flowchart TD
    START([User opens WorkbookLM]) --> CREATE["Create new notebook\n'AI Research Notes'"]
    CREATE --> UPLOAD_CHOICE{How to add sources?}

    UPLOAD_CHOICE -->|Upload files| UPLOAD[Upload 2 PDFs\n+ 1 TXT file]
    UPLOAD_CHOICE -->|Paste URLs| URL[Submit 2 web article URLs]
    UPLOAD_CHOICE -->|Deep search| SEARCH["Search: 'attention\nmechanism papers'"]

    UPLOAD --> PENDING1[Sources appear with\nPending badges]
    URL --> PENDING2[Sources appear with\nPending badges]
    SEARCH --> RESULTS[Review 10 search results]
    RESULTS --> SELECT[Select 3 relevant results]
    SELECT --> PENDING3[3 sources added\nwith Pending badges]

    PENDING1 & PENDING2 & PENDING3 --> PROCESSING[Background: Worker\nprocesses each source]
    PROCESSING --> COMPLETED[All sources show\ngreen ✓ badges]

    COMPLETED --> INTERACT_CHOICE{What to do with\nthe notebook?}

    INTERACT_CHOICE -->|Ask questions| QA[Type: 'What are the key\ndifferences between\nself-attention and\ncross-attention?']
    INTERACT_CHOICE -->|Get summary| SUMMARY[Click 'Generate Summary']
    INTERACT_CHOICE -->|Listen| AUDIO[Click 'Audio Overview']
    INTERACT_CHOICE -.->|Explore connections — P8| GRAPH[Open Graph tab]

    QA --> ANSWER[Streaming answer appears\nwith citation chips\nlinked to source pages]
    ANSWER --> FOLLOWUP{Follow up?}
    FOLLOWUP -->|Yes| QA
    FOLLOWUP -->|No| DONE

    SUMMARY --> SUM_RESULT[Multi-source summary\nwith cross-references]
    SUM_RESULT --> DONE

    AUDIO --> AUDIO_RESULT[Audio player appears\nwith conversational\noverview]
    AUDIO_RESULT --> DONE

    GRAPH -.-> GRAPH_BUILT{Graph built?}
    GRAPH_BUILT -.->|No| BUILD[Click 'Build knowledge graph'\nbackground extraction runs]
    BUILD -.-> GRAPH_VIEW
    GRAPH_BUILT -.->|Yes| GRAPH_VIEW[Force-directed graph\ncolored by community]
    GRAPH_VIEW -.-> CLICK_EDGE[Click a relationship edge]
    CLICK_EDGE -.-> EVIDENCE_VIEW[See the exact passages\nthe relation was\nextracted from]
    EVIDENCE_VIEW -.-> MULTIHOP[Ask a multi-hop question\nanswered via traversal]
    MULTIHOP -.-> DONE

    DONE([Continue working\nor create new notebook])

    style GRAPH stroke-dasharray: 5 5
    style GRAPH_VIEW stroke-dasharray: 5 5
    style MULTIHOP stroke-dasharray: 5 5
```

---

## 12. Error Handling Flow

```mermaid
flowchart TD
    ERROR([Error occurs]) --> CLASSIFY{Error type?}

    CLASSIFY -->|User input\nvalidation| USER_ERR[Return 4xx\nwith actionable message]
    USER_ERR --> USER_RESPONSE[Frontend shows\ninline error\nUser corrects and retries]

    CLASSIFY -->|Transient infra\nOllama timeout\nQdrant reset\nLLM rate limit| TRANSIENT[Log warning\nwith context]
    TRANSIENT --> WHERE{Where did\nit occur?}

    WHERE -->|In worker| WORKER_RETRY{retry_count\n< max_retries?}
    WORKER_RETRY -->|Yes| ARQ_RETRY[Raise Retry with\ndefer = retry_delay_seconds × job_try\n5s → 10s → 15s]
    WORKER_RETRY -->|No| DEAD_JOB[Mark job: dead\nMark source: failed\nStore error_message]
    DEAD_JOB --> NOTIFY_USER[Frontend shows\nfailed badge\n+ retry button]

    WHERE -->|In API request| API_RETRY[Return 503\nRetry-After header\nFrontend shows\nretry option]

    CLASSIFY -->|Fatal\nCorrupted file\nUnrecoverable parse| FATAL[Log error\nwith full traceback]
    FATAL --> MARK_FAILED[Mark source: failed\nerror_message:\nhuman-readable]
    MARK_FAILED --> NOTIFY_USER

    CLASSIFY -->|LLM generation\nfailure mid-stream| STREAM_ERR[Emit SSE error event]
    STREAM_ERR --> PARTIAL[Frontend shows\npartial response\n+ error notice\nMessage NOT persisted]

    CLASSIFY -.->|Graph layer — P8| GRAPH_ERR{Read or write?}
    GRAPH_ERR -.->|Read: traversal| SWALLOW[Log warning\nDrop graph candidates\nAnswer from vector results\nNO user-facing error]
    GRAPH_ERR -.->|Write: extraction\nor Neo4j MERGE| GRAPH_JOB[Retry with backoff\nthen graph_status = failed\nsources.status stays completed]
    GRAPH_JOB -.-> GRAPH_UI[Graph tab shows\npartial coverage\n+ rebuild option\nSearch unaffected]
```

**The graph layer's error philosophy differs deliberately from the rest of the system:** every other component surfaces failures to the user, because a failed ingestion means missing knowledge. A failed graph traversal means *slightly worse ranking* on an answer the user still receives, so it is logged and swallowed. Surfacing it would train the user to distrust answers that are, in fact, fine.

---

## 13. Data Flow Diagram (Level 0 — Context)

```mermaid
flowchart LR
    USER((End User)) -->|documents,\nqueries,\nURLs| SYSTEM[WorkbookLM\nSystem]
    SYSTEM -->|answers with citations,\nsummaries,\naudio,\nsource status| USER

    OLLAMA[(Ollama)] <-->|embed requests\n/ vectors| SYSTEM
    LLM[(LLM API)] <-->|prompts\n/ completions| SYSTEM
    COHERE[(Reranker)] <-->|chunks + query\n/ scores| SYSTEM
    WEB[(Web Search\nAPI)] <-->|search query\n/ results| SYSTEM
```

### 13.1 Data Flow Diagram (Level 1 — Major Processes)

```mermaid
flowchart TB
    USER((End User))

    USER -->|file / URL| P1[1.0 Source\nManagement]
    P1 -->|source record| DB[(PostgreSQL)]
    P1 -->|original file| OS[(Object\nStorage)]
    P1 -->|job| Q[(Job Queue)]

    Q -->|job| P2[2.0 Ingestion\nProcessing]
    OS -->|file| P2
    P2 -->|status update| DB
    P2 -->|chunks + vectors| QD[(Qdrant)]
    P2 -->|embed request| OLLAMA[(Ollama)]

    USER -->|query| P3[3.0 Retrieval\n& Generation]
    P3 -->|search| QD
    P3 -->|embed query| OLLAMA
    P3 -->|rerank| COHERE[(Reranker)]
    P3 -->|generate| LLM[(LLM API)]
    P3 -->|chat history| DB
    P3 -->|cited answer| USER

    USER -->|summary\nrequest| P4[4.0 Summary\nGeneration]
    P4 -->|fetch chunks| QD
    P4 -->|generate| LLM
    P4 -->|summary| USER

    USER -->|search query| P5[5.0 Deep\nSearch]
    P5 -->|web search| WEB[(Web\nSearch API)]
    P5 -->|re-rank| LLM
    P5 -->|results| USER
    USER -->|selected URLs| P1

    P2 -.->|completed source| P6[6.0 Graph\nConstruction — P8]
    QD -.->|chunk text| P6
    P6 -.->|extract + summarize| LLM
    P6 -.->|nodes + edges| NEO[(Neo4j)]
    P6 -.->|graph_status| DB

    NEO -.->|subgraph +\nevidence chunk IDs| P3
    USER -.->|graph exploration| P7[7.0 Graph\nExploration — P8]
    NEO -.->|entities, relations,\ncommunities| P7
    P7 -.->|graph + evidence| USER
```

Process 6.0 hangs off 2.0 (ingestion) rather than sitting between it and 3.0 — the graph is built *after* content is already searchable. Process 3.0 gains one optional input from Neo4j and is otherwise unchanged: it still emits a cited answer assembled from chunks, whether those chunks came from vector search, graph traversal, or both.

---

## 14. Concurrency & Threading Model

```mermaid
graph TB
    subgraph API Process [API Process - uvicorn]
        direction TB
        EL[asyncio Event Loop]
        EL --> H1[Request Handler 1\nquery path - sync call to rag/]
        EL --> H2[Request Handler 2\nupload path - store + enqueue]
        EL --> H3[Request Handler 3\nSSE streaming]
        EL --> H4[Request Handler N\n...]
    end

    subgraph Worker Process [Worker Process - arq]
        direction TB
        WEL[asyncio Event Loop]
        WEL --> J1[Job 1: Ingest PDF\ncalls rag/ ingestion]
        WEL --> J2[Job 2: Ingest Web\ncalls rag/ ingestion]
        WEL --> J3[Job 3: Ingest Text\ncalls rag/ ingestion]
        WEL -.-> G1[Graph job 1 — P8\nLLM extraction, slow]
        WEL -.-> G2[Graph job 2 — P8]
        NOTE[ingestion max_jobs = 3\ngraph max_jobs = 2 — P8]
    end

    subgraph Shared Resources
        PG[(PostgreSQL\nconnection pool\nper process)]
        REDIS[(Redis\nconnection pool)]
        QD[(Qdrant\nconnection pool)]
        NEO[(Neo4j\nconnection pool — P8)]
    end

    API_PROCESS --> PG & REDIS & QD
    Worker_Process --> PG & REDIS & QD

    style NOTE fill:none,stroke:none
```

**Key concurrency decisions:**

The API process and worker process are separate OS processes sharing no memory. They communicate exclusively through Redis (job queue) and PostgreSQL (state). This avoids GIL contention and lets them scale independently — multiple worker replicas can drain the queue faster without touching the API.

Within each process, concurrency is async (asyncio). The API handles many concurrent HTTP requests on a single event loop. The worker runs up to `max_jobs` (default: 3) concurrent ingestion tasks. All external I/O (DB queries, Qdrant calls, Ollama requests, LLM API calls) uses async clients so the event loop is never blocked.

**`crawl4ai` changes that arithmetic and is the reason it is not the default.** `max_jobs = 3` with the `manual` fetch method means three HTTP requests in flight; with `crawl4ai` it means up to three headless Chromium instances in the worker container, each of which costs hundreds of megabytes and seconds of CPU, and none of which the asyncio event loop can overlap the way it overlaps socket reads. A deployment that turns `crawl4ai` on should lower `max_jobs`, raise `job_timeout_seconds`, and give the browser its own container (architecture.md §8.5) — otherwise a batch of three JavaScript-heavy pages is enough to make the worker look hung.

**Phase 8 addition — queue separation.** Graph jobs run on a *separate ARQ queue* consumed by the same worker process, with its own lower concurrency limit (default 2) and a longer timeout (1800s vs. 600s). The separation exists because the two workloads have opposite characteristics: ingestion is embedding-bound, bounded, and blocks a user who is watching a spinner; graph extraction is LLM-bound, unbounded in cost, and blocks nobody. A shared queue would let a batch of graph jobs delay the ingestion the user is actually waiting on. On the read path, `GraphRetriever` runs *concurrently* with `HybridSearch` under `asyncio.gather` with a traversal timeout, so graph latency is bounded by the vector path rather than added to it.

---

## 15. Traceability Matrix

Maps use cases to components, API endpoints, and data stores.

| Use Case | API Endpoint | RAG Module | DB Tables | Qdrant | Object Storage | Neo4j *(P8)* |
|---|---|---|---|---|---|---|
| UC-11: Sign In | /me | — | users (JIT insert) | — | — | — |
| UC-12: Administer Users | /admin/users, /admin/notebooks, /admin/usage, /admin/audit | — | users, admin_actions, llm_calls | — | — | — |
| UC-1: Notebook CRUD | /notebooks | — | notebooks (owned) | create/drop collection | — | create/detach-delete `:Notebook` |
| UC-1a: Upload Source | /notebooks/{id}/sources (POST multipart) | IngestionService | sources | upsert points | write original before commit | — |
| UC-1b: Submit URL | /notebooks/{id}/add-url (POST JSON) | IngestionService, WebLoader | sources | upsert points | worker writes the fetched page | — |
| UC-2: Deep Search | /deep-search | — | — | — | — | — |
| UC-2a: Ingest Results | /deep-search/ingest | IngestionService, WebLoader | sources | upsert points | worker writes the fetched page | — |
| UC-3: Grounded Q&A | /chat (POST SSE) | RetrievalPipeline, GenerationService | chat_sessions, chat_messages | search points | — | — |
| UC-4: Summary | /summary (POST SSE) | GenerationService, Summarizer | — | scroll points | — | — |
| UC-5: Audio | /audio (POST) | GenerationService, TTS | — | scroll points | write audio file | — |
| UC-8: Delete Source | /sources/{id} (DELETE) | — | sources | delete points | delete file | delete source subgraph |
| **BP-3: Build Graph** *(P8)* | /graph/build (POST), /graph/status (GET) | GraphExtractor, EntityResolver, CommunityBuilder | sources.graph_status, graph_jobs, notebooks.graph_enabled | scroll points (read chunk text) | — | MERGE nodes + edges, GDS Leiden |
| **UC-9: Explore Graph** *(P8)* | /graph (GET), /graph/entities/{id} (GET) | GraphStore | — | — | — | neighborhood traversal |
| **HITL-1: Resolve Review Task** *(P9c)* | /review/tasks (GET), /review/tasks/{id}/resolve (POST) | gate nodes in IngestionService / GraphExtractor / EntityResolver | review_tasks | — | — | MERGE on corrective merge run |
| **UC-10: Multi-Hop Q&A** *(P8)* | /chat (POST SSE, `retrieval_mode`) | RetrievalPipeline + GraphRetriever, GenerationService | chat_sessions, chat_messages | search points | — | k-hop traversal, community read |

Two things this table makes visible. The RAG Module column is empty for both auth use cases — `src/rag/` is untouched by authentication, which is the dependency rule holding under a genuinely cross-cutting feature. And every row below UC-12 is reached through `owned_notebook`, so the ownership check appears once in the system rather than once per row.

---

*This document is the behavioral specification of WorkbookLM. It should be read alongside the Architecture Detail document (structural specification) and updated as implementation reveals new edge cases or design refinements.*