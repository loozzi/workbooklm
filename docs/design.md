# WorkbookLM — Detail Design & UML Document

> **Version:** 1.0
> **Author:** Nguyen Quang Thao
> **Date:** August 2026
> **Parent Documents:** Project Proposal v1.0, Architecture Detail v1.0
> **Status:** Living Document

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
        Worker((Async Worker))
        Scheduler((Eval Runner))
    end

    subgraph WorkbookLM System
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

        subgraph Internal
            UC6[UC-6: CLI Retrieval]
            UC7[UC-7: Eval Pipeline Execution]
        end

        subgraph Background Processing
            BP1[Process Ingestion Job]
            BP2[Retry Failed Ingestion]
        end
    end

    User --> UC1
    User --> UC1a
    User --> UC1b
    User --> UC2
    User --> UC2a
    User --> UC3
    User --> UC4
    User --> UC5
    User --> UC8

    UC1a -.->|includes| BP1
    UC1b -.->|includes| BP1
    UC2a -.->|includes| BP1
    BP1 -.->|extends| BP2

    Worker --> BP1
    Worker --> BP2

    Scheduler --> UC6
    Scheduler --> UC7
```

### 2.2 Use Case Relationships

```mermaid
graph LR
    UC1a[Upload Document] -->|includes| VAL[Validate File]
    UC1a -->|includes| DEDUP[Deduplicate by Hash]
    UC1a -->|includes| STORE[Store to Object Storage]
    UC1a -->|includes| ENQUEUE[Enqueue Ingestion Job]

    UC1b[Submit URL] -->|includes| VAL_URL[Validate URL]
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
| **Preconditions** | Notebook exists; source count < max_sources_per_notebook (20) |
| **Postconditions** | Source record in PostgreSQL (status: pending); original file in object storage; ingestion job enqueued |
| **Trigger** | User drags a file or clicks "Upload" in the source panel |

**Main Flow:**

| Step | Actor | System |
|---|---|---|
| 1 | User selects or drags a file (PDF or TXT) | |
| 2 | | Frontend validates file extension client-side |
| 3 | | POST /notebooks/{id}/sources (multipart) |
| 4 | | Validate: file size ≤ 50MB, source_type supported, source count < 20 |
| 5 | | Compute SHA-256 content_hash from file bytes |
| 6 | | Check (notebook_id, content_hash) uniqueness in PostgreSQL |
| 7 | | Store file to object storage: `{notebook_id}/{source_id}/{filename}` |
| 8 | | INSERT source record (status: "pending") |
| 9 | | INSERT ingestion_job record (status: "queued") |
| 10 | | Enqueue job to ARQ/Redis |
| 11 | | Return 202 Accepted with source details |
| 12 | | Frontend shows source in panel with "Pending" badge |
| 13 | | Frontend begins polling GET /sources/{id} every 2 seconds |

**Alternative Flows:**

| ID | Condition | Flow |
|---|---|---|
| 1a | File exceeds 50MB | Return 413; frontend shows "File too large (max 50MB)" |
| 1b | Unsupported file type | Return 422; frontend shows "Unsupported format" |
| 1c | Duplicate content_hash | Return 409 Conflict with existing source_id; frontend shows "This document already exists in this notebook" |
| 1d | Source count at limit | Return 422; frontend shows "Maximum 20 sources per notebook" |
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
| **Preconditions** | Notebook exists; source count < 20 |
| **Postconditions** | Source record created; URL fetch + ingestion job enqueued |
| **Trigger** | User pastes a URL and clicks "Add Source" |

**Main Flow:**

| Step | Actor | System |
|---|---|---|
| 1 | User pastes a URL into the source input field | |
| 2 | | Frontend validates URL format (basic regex) |
| 3 | | POST /notebooks/{id}/sources with `{ url, source_type: "web" }` |
| 4 | | Server-side validate: URL scheme is http/https, domain is reachable (HEAD request with 5s timeout) |
| 5 | | Compute content_hash from normalized URL (strip fragments, trailing slashes) |
| 6 | | Check (notebook_id, content_hash) uniqueness |
| 7 | | INSERT source record (status: "pending", filename: URL) |
| 8 | | INSERT ingestion_job record |
| 9 | | Enqueue job (worker will fetch, parse, chunk, embed) |
| 10 | | Return 202 Accepted |

**Alternative Flows:**

| ID | Condition | Flow |
|---|---|---|
| 1a | Invalid URL format | Return 422 |
| 1b | URL already exists in notebook | Return 409 Conflict |
| 1c | HEAD request fails (unreachable) | Return 422 with "URL is not reachable"; user can retry later |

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

---

### 3.5 UC-3: Grounded Q&A with Inline Citations

| Field | Value |
|---|---|
| **ID** | UC-3 |
| **Name** | Grounded Q&A with Inline Citations |
| **Actor** | End User |
| **Priority** | Critical |
| **Preconditions** | Notebook exists; at least 1 source with status "completed" |
| **Postconditions** | Answer stored in chat_messages with citations_json; no unverified claims in response |
| **Trigger** | User types a question in the chat panel and presses Enter |

**Main Flow:**

| Step | Actor | System |
|---|---|---|
| 1 | User types a question | |
| 2 | User presses Enter or clicks Send | |
| 3 | | POST /notebooks/{id}/chat (SSE) |
| 4 | | Validate notebook has ≥ 1 completed source |
| 5 | | Create or resume chat_session |
| 6 | | INSERT user message into chat_messages |
| 7 | | **Query Rewrite:** Generate HyDE hypothetical document or multi-query expansion |
| 8 | | **Hybrid Search:** For each rewritten query, execute dense + sparse search against Qdrant collection |
| 9 | | **RRF Fusion:** Merge and deduplicate results using Reciprocal Rank Fusion |
| 10 | | **Rerank:** Score candidates with cross-encoder, take top-k |
| 11 | | **Generate:** Build prompt with system instructions + retrieved chunks + chat history + user query |
| 12 | | Stream LLM response token-by-token → SSE "token" events |
| 13 | | Parse structured citation output from LLM response |
| 14 | | **Verify:** For each (claim, chunk_id) pair, check semantic similarity ≥ threshold |
| 15 | | Emit SSE "citation" events with verified/unverified flag |
| 16 | | Emit SSE "done" event with metadata |
| 17 | | INSERT assistant message into chat_messages with citations_json |
| 18 | | Frontend renders completed answer with clickable citation chips |

**Alternative Flows:**

| ID | Condition | Flow |
|---|---|---|
| 3a | No completed sources | Return 422 "No sources have been processed yet. Please wait for ingestion to complete." |
| 3b | Retrieval returns 0 chunks | Generate answer stating "I couldn't find relevant information in your sources for this question." |
| 3c | User provides session_id | Load previous chat_messages as context for multi-turn conversation |
| 3d | Some citations fail verification | Include in response with `verified: false` and lower confidence; frontend renders these with a visual distinction (dimmed or warning icon) |

**Exception Flows:**

| ID | Condition | Flow |
|---|---|---|
| E1 | LLM API timeout or rate limit | Emit SSE "error" event; frontend shows "Generation failed, please try again" with retry button |
| E2 | Qdrant unreachable | Return 503; log alert |
| E3 | Stream interrupted mid-response | Frontend shows partial answer with "Response interrupted" notice; partial message is NOT persisted |

---

### 3.6 UC-4: Auto-Generated Notebook Summary

| Field | Value |
|---|---|
| **ID** | UC-4 |
| **Name** | Auto-Generated Notebook Summary |
| **Actor** | End User |
| **Priority** | Medium |
| **Preconditions** | Notebook has ≥ 1 completed source |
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
| **Preconditions** | Notebook has ≥ 1 completed source; TTS service available |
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

## 4. State Machine Diagrams

### 4.1 Source Status Lifecycle

```mermaid
stateDiagram-v2
    [*] --> pending : Source created\n(upload accepted,\njob enqueued)

    pending --> processing : Worker picks up job

    processing --> completed : Ingestion succeeds\n(chunks in Qdrant)
    processing --> failed : Ingestion fails\n(error stored)

    failed --> pending : User clicks "Retry"\n(new job enqueued)
    failed --> [*] : User deletes source

    completed --> [*] : User deletes source

    note right of pending
        File is in object storage.
        No chunks in Qdrant yet.
        Frontend shows spinner.
    end note

    note right of processing
        Worker is running:
        load → chunk → embed → upsert.
        Frontend shows progress.
    end note

    note right of completed
        Chunks searchable in Qdrant.
        chunk_count populated.
        Frontend shows green check.
    end note

    note right of failed
        error_message populated.
        Original file still in storage.
        Frontend shows red X + retry button.
    end note
```

### 4.2 Ingestion Job Status Lifecycle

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

    API->>API: Validate file size ≤ 50MB
    API->>API: Compute SHA-256 content_hash
    API->>DB: SELECT WHERE (notebook_id, content_hash)
    DB-->>API: No duplicate found

    API->>OS: PUT {notebook_id}/{source_id}/{filename}
    OS-->>API: Stored OK

    API->>DB: INSERT source (status: pending)
    API->>DB: INSERT ingestion_job (status: queued)
    API->>Q: Enqueue(source_id, notebook_id)
    API-->>FE: 202 Accepted { source_id, status: pending }

    FE->>User: Show source with "Pending" badge

    loop Poll every 2 seconds
        FE->>API: GET /sources/{source_id}
        API->>DB: SELECT source status
        DB-->>API: status: pending
        API-->>FE: { status: pending }
    end

    Q->>W: Dequeue job(source_id, notebook_id)
    W->>DB: UPDATE source status → processing
    W->>DB: UPDATE job status → running, started_at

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

    W->>DB: UPDATE source status → completed, chunk_count: 47
    W->>DB: UPDATE job status → completed, completed_at
    W->>W: Delete temp file

    FE->>API: GET /sources/{source_id}
    API->>DB: SELECT source status
    DB-->>API: status: completed
    API-->>FE: { status: completed, chunk_count: 47 }

    FE->>User: Update badge to green ✓ (47 chunks)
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

    W->>DB: UPDATE source → completed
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
    FE->>API: POST /notebooks/{id}/chat (SSE)

    API->>DB: Validate notebook has completed sources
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
        API-->>FE: SSE event: token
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
    API-->>FE: SSE event: citation (×N)
    API-->>FE: SSE event: done

    API->>DB: INSERT assistant message + citations_json

    FE->>User: Render citation chips (clickable)
```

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

    API->>DB: Get all completed sources for notebook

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

---

## 6. Activity Diagrams

### 6.1 Full Ingestion Process (Worker)

```mermaid
flowchart TD
    START([Worker dequeues job]) --> UPDATE_STATUS[Update source status → processing]
    UPDATE_STATUS --> DOWNLOAD[Download file from object storage]
    DOWNLOAD --> DETECT{Detect source type}

    DETECT -->|PDF| PDF_LOAD[PdfLoader.load]
    DETECT -->|Web| WEB_LOAD[WebLoader.load\nfetch + strip boilerplate]
    DETECT -->|Text| TXT_LOAD[TextLoader.load\ndetect encoding]

    PDF_LOAD --> HAS_TABLES{Document has tables?}
    HAS_TABLES -->|Yes| COMPOSITE[CompositeChunker\nStructural + Table]
    HAS_TABLES -->|No| STRUCTURAL[StructuralChunker\nheading-aware]

    WEB_LOAD --> RECURSIVE[RecursiveChunker]
    TXT_LOAD --> RECURSIVE

    COMPOSITE --> ENRICH[Metadata Enrichment\nsource_id, chunk_index,\nsection_path, page_number]
    STRUCTURAL --> ENRICH
    RECURSIVE --> ENRICH

    ENRICH --> FILTER_SIZE{chunk.token_count\n≥ min_chunk_size?}
    FILTER_SIZE -->|No| DISCARD[Discard chunk]
    FILTER_SIZE -->|Yes| EMBED[Embed batch via Ollama\ndense vectors]

    EMBED --> SPARSE[Generate sparse vectors\nBM25/IDF]
    SPARSE --> UPSERT[Upsert to Qdrant\nwith payload metadata]

    UPSERT --> SUCCESS[Update source → completed\nSet chunk_count]
    SUCCESS --> CLEANUP[Delete temp file]
    CLEANUP --> DONE([Job complete])

    DOWNLOAD -->|Error| FAIL_HANDLER
    PDF_LOAD -->|Error| FAIL_HANDLER
    WEB_LOAD -->|Error| FAIL_HANDLER
    EMBED -->|Error| FAIL_HANDLER
    UPSERT -->|Error| FAIL_HANDLER

    FAIL_HANDLER[Handle Failure] --> RETRY_CHECK{retry_count\n< max_retries?}
    RETRY_CHECK -->|Yes| RETRY[Set status → failed\nARQ auto-retries\nwith backoff]
    RETRY_CHECK -->|No| DEAD[Set status → failed\nJob marked dead\nStore error_message]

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

    DENSE --> RRF[RRF Fusion\nscore = Σ 1/(k + rank)]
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
        +SourceMetadata metadata
        +list~TextBlock~ blocks
        +list~Table~ tables
        +bool has_tables
        +int page_count
    }

    class TextBlock {
        +str text
        +str block_type
        +int heading_level
        +int page_number
        +int char_start
    }

    class SourceMetadata {
        +str source_id
        +str source_type
        +str filename
        +str url
        +str content_hash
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
        +load(file_path, metadata) LoadedDocument
    }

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
        -BaseChatModel llm
        -CitationVerifier verifier
        +generate_answer(query, chunks, history, stream) CitedAnswer
        +generate_summary(chunks, stream) CitedAnswer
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
```

### 7.3 Infrastructure & API Layer

```mermaid
classDiagram
    class ObjectStorageProtocol {
        <<interface>>
        +upload(key, data, content_type) str
        +download(key) bytes
        +delete(key) void
        +delete_prefix(prefix) void
    }

    class MinIOStorage {
        -str endpoint
        -str bucket
        +upload(key, data, content_type) str
        +download(key) bytes
        +delete(key) void
        +delete_prefix(prefix) void
    }

    class S3Storage {
        -str bucket
        -str region
        +upload(key, data, content_type) str
        +download(key) bytes
        +delete(key) void
        +delete_prefix(prefix) void
    }

    class FilesystemStorage {
        -Path base_path
        +upload(key, data, content_type) str
        +download(key) bytes
        +delete(key) void
        +delete_prefix(prefix) void
    }

    ObjectStorageProtocol <|.. MinIOStorage
    ObjectStorageProtocol <|.. S3Storage
    ObjectStorageProtocol <|.. FilesystemStorage

    class IngestionWorker {
        +process_ingestion_job(ctx, source_id, notebook_id) void
        -_update_source_status(db, source_id, status) void
        -_download_to_temp(storage, storage_key) Path
    }

    IngestionWorker --> ObjectStorageProtocol
    IngestionWorker --> IngestionService

    class NotebookRouter {
        +create_notebook(request) Notebook
        +list_notebooks() list~Notebook~
        +get_notebook(id) NotebookDetail
        +delete_notebook(id) void
    }

    class SourceRouter {
        +upload_source(notebook_id, file) Source
        +submit_url(notebook_id, request) Source
        +list_sources(notebook_id) list~Source~
        +get_source(id) SourceDetail
        +delete_source(id) void
        +retry_source(id) Source
    }

    class ChatRouter {
        +chat(notebook_id, request) SSEResponse
        +list_sessions(notebook_id) list~ChatSession~
        +get_messages(session_id) list~ChatMessage~
    }
```

---

## 8. Entity Relationship Diagram

```mermaid
erDiagram
    NOTEBOOK ||--o{ SOURCE : contains
    NOTEBOOK ||--o{ CHAT_SESSION : has
    SOURCE ||--o{ INGESTION_JOB : triggers
    CHAT_SESSION ||--o{ CHAT_MESSAGE : contains

    NOTEBOOK {
        uuid id PK
        varchar name
        text description
        timestamp created_at
        timestamp updated_at
    }

    SOURCE {
        uuid id PK
        uuid notebook_id FK
        varchar filename
        enum source_type "pdf | web | text"
        varchar content_hash
        bigint file_size_bytes
        varchar storage_key
        enum status "pending | processing | completed | failed"
        text error_message
        int chunk_count
        jsonb metadata_json
        timestamp created_at
        timestamp updated_at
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
        enum role "user | assistant"
        text content
        jsonb citations_json
        jsonb retrieved_chunks_json
        varchar model_name
        timestamp created_at
    }
```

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
    end

    subgraph Infrastructure
        PG[(PostgreSQL)]
        QD[(Qdrant)]
        REDIS[(Redis)]
        MINIO[(MinIO / S3)]
        OLLAMA[Ollama]
        LLM_API[LLM API<br/>OpenAI / Anthropic]
        COHERE[Cohere Rerank]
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
```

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
            API_C[API Container<br/>uvicorn :8000]
            WORKER_C[Worker Container<br/>arq process]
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
```

---

## 11. Process Flow: End-to-End User Journey

```mermaid
flowchart TD
    START([User opens WorkbookLM]) --> CREATE[Create new notebook\n"AI Research Notes"]
    CREATE --> UPLOAD_CHOICE{How to add sources?}

    UPLOAD_CHOICE -->|Upload files| UPLOAD[Upload 2 PDFs\n+ 1 TXT file]
    UPLOAD_CHOICE -->|Paste URLs| URL[Submit 2 web article URLs]
    UPLOAD_CHOICE -->|Deep search| SEARCH[Search: "attention\nmechanism papers"]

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

    QA --> ANSWER[Streaming answer appears\nwith citation chips\nlinked to source pages]
    ANSWER --> FOLLOWUP{Follow up?}
    FOLLOWUP -->|Yes| QA
    FOLLOWUP -->|No| DONE

    SUMMARY --> SUM_RESULT[Multi-source summary\nwith cross-references]
    SUM_RESULT --> DONE

    AUDIO --> AUDIO_RESULT[Audio player appears\nwith conversational\noverview]
    AUDIO_RESULT --> DONE

    DONE([Continue working\nor create new notebook])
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
    WORKER_RETRY -->|Yes| ARQ_RETRY[ARQ auto-retries\nwith exponential backoff\n30s → 60s → 120s]
    WORKER_RETRY -->|No| DEAD_JOB[Mark job: dead\nMark source: failed\nStore error_message]
    DEAD_JOB --> NOTIFY_USER[Frontend shows\nfailed badge\n+ retry button]

    WHERE -->|In API request| API_RETRY[Return 503\nRetry-After header\nFrontend shows\nretry option]

    CLASSIFY -->|Fatal\nCorrupted file\nUnrecoverable parse| FATAL[Log error\nwith full traceback]
    FATAL --> MARK_FAILED[Mark source: failed\nerror_message:\nhuman-readable]
    MARK_FAILED --> NOTIFY_USER

    CLASSIFY -->|LLM generation\nfailure mid-stream| STREAM_ERR[Emit SSE error event]
    STREAM_ERR --> PARTIAL[Frontend shows\npartial response\n+ error notice\nMessage NOT persisted]
```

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
```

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
        NOTE[max_jobs = 3\nconcurrent ingestions]
    end

    subgraph Shared Resources
        PG[(PostgreSQL\nconnection pool\nper process)]
        REDIS[(Redis\nconnection pool)]
        QD[(Qdrant\nconnection pool)]
    end

    API_PROCESS --> PG & REDIS & QD
    Worker_Process --> PG & REDIS & QD

    style NOTE fill:none,stroke:none
```

**Key concurrency decisions:**

The API process and worker process are separate OS processes sharing no memory. They communicate exclusively through Redis (job queue) and PostgreSQL (state). This avoids GIL contention and lets them scale independently — multiple worker replicas can drain the queue faster without touching the API.

Within each process, concurrency is async (asyncio). The API handles many concurrent HTTP requests on a single event loop. The worker runs up to `max_jobs` (default: 3) concurrent ingestion tasks. All external I/O (DB queries, Qdrant calls, Ollama requests, LLM API calls) uses async clients so the event loop is never blocked.

---

## 15. Traceability Matrix

Maps use cases to components, API endpoints, and data stores.

| Use Case | API Endpoint | RAG Module | DB Tables | Qdrant | Object Storage |
|---|---|---|---|---|---|
| UC-1: Notebook CRUD | /notebooks | — | notebooks | create/drop collection | — |
| UC-1a: Upload Source | /sources (POST multipart) | IngestionService | sources, ingestion_jobs | upsert points | write original |
| UC-1b: Submit URL | /sources (POST JSON) | IngestionService | sources, ingestion_jobs | upsert points | write fetched content |
| UC-2: Deep Search | /deep-search | — | — | — | — |
| UC-2a: Ingest Results | /deep-search/ingest | IngestionService | sources, ingestion_jobs | upsert points | write fetched content |
| UC-3: Grounded Q&A | /chat (POST SSE) | RetrievalPipeline, GenerationService | chat_sessions, chat_messages | search points | — |
| UC-4: Summary | /summary (POST SSE) | GenerationService, Summarizer | — | scroll points | — |
| UC-5: Audio | /audio (POST) | GenerationService, TTS | — | scroll points | write audio file |
| UC-8: Delete Source | /sources/{id} (DELETE) | — | sources, ingestion_jobs | delete points | delete file |

---

*This document is the behavioral specification of WorkbookLM. It should be read alongside the Architecture Detail document (structural specification) and updated as implementation reveals new edge cases or design refinements.*