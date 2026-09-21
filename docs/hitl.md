# WorkbookLM — Human-in-the-Loop Design

> **Version:** 1.1
> **Author:** Nguyen Quang Thao
> **Date:** August 2026
> **Parent Documents:** Project Proposal v1.1, High-Level Architecture v1.0
> **Status:** Living Document — Phase 9a partially in scope, Phase 9b planned

---

## 1. Purpose & Audience

This document specifies where a human is deliberately placed inside WorkbookLM's automated flows: which decisions the system refuses to make alone, what it asks of the user, and what it does with the answer.

Written for whoever implements the feedback surfaces and the eval pipeline. It assumes the retrieval and generation design in `architecture.md` §5 and the evaluation framework in `proposal.md` §8.

**Position in the document set:**

| Document | Question |
|---|---|
| `high-level-architecture.md` | What are the parts |
| `software-architecture.md` | How the code is organized |
| **`hitl.md`** ← you are here | Where humans sit inside the automation, and why |
| `architecture.md` | Exact schemas and contracts |
| `design.md` | Runtime behavior |

---

## 2. Why HITL Belongs in This Project

HITL is usually justified as safety or UX polish. Here the argument is narrower and stronger: **it is the data acquisition strategy for the evaluation framework.**

The project's stated success criterion is that retrieval quality is measurable (`proposal.md` §13). But three numbers that govern system behavior are currently hardcoded constants:

| Constant | Where | Current Justification |
|---|---|---|
| `similarity_threshold = 0.75` | `CitationVerifier` (`architecture.md` §5.3) | "Tune on eval set" |
| `merge_threshold = 0.92` | `EntityResolver` (`architecture.md` §5.5) | "Tuned on the eval set, not chosen by eye" |
| `rerank_top_k = 5` | `RetrievalConfig` (`architecture.md` §5.2) | Convention |

That eval set is `eval/dataset/qa_pairs.jsonl` — hand-authored, therefore small, therefore stale relative to how the system is actually used. Tuning three thresholds against perhaps fifty hand-written questions is not measurement; it is overfitting to the author's imagination of what users ask.

HITL closes that gap. Every real question a user asks is an unlabeled eval example. Every citation the user confirms or rejects is a label. The purpose of the surfaces below is to harvest those labels at near-zero friction and feed them back into the eval set and the threshold calibration.

The secondary benefit — users trust a system that admits uncertainty and lets them correct it — is real but is not the reason this exists.

---

## 3. Where the Human Already Is

Before designing anything new, an honest inventory. The current design already contains four deliberate human gates:

| # | Gate | Where Specified | What It Prevents |
|---|---|---|---|
| G1 | **Source selection after deep search** — nothing is auto-ingested; the user picks from ranked results | `design.md` §3.4, steps 8–11 | Corpus pollution from a bad search query |
| G2 | **Unverified citations are flagged, not dropped** — rendered with visual distinction, user judges | `design.md` §3.5, alt-flow 3d | Silently discarding valid claims *and* silently passing invalid ones |
| G3 | **Retry is user-triggered** after retries are exhausted | `design.md` §4.1, `architecture.md` §8.1 | Infinite retry loops on genuinely broken input |
| G4 | **Graph build is opt-in per notebook** | `proposal.md` §9.5 | Spending extraction cost the user did not ask for |

Two of these four are branches *inside* a running pipeline (G1, G3); the other two are not (§6.4 sorts them out). The distinction matters once the mechanism is specified, not before.

**The gap:** all four gates take input from the human and none of them *record* it. G2 is the most wasteful — the system computes a confidence score, shows the user a flagged claim, the user forms a judgment, and that judgment evaporates. The entire HITL design below is mostly about not throwing that away.

---

## 4. The Loops

```mermaid
graph TB
    SYS["WorkbookLM<br/>automated pipeline"]
    USER((Human))

    subgraph L1["Loop 1 — Inline feedback (seconds)"]
        FB["Answer rating<br/>Per-citation confirm / reject"]
    end

    subgraph L2["Loop 2 — Corpus curation (already built)"]
        CUR["Select sources · delete · retry"]
    end

    subgraph L3["Loop 3 — Review queue (minutes, batched)"]
        RQ["Ambiguous entity merges<br/>Low-confidence answers<br/>Failed ingestions"]
    end

    subgraph L4["Loop 4 — Eval curation (deliberate)"]
        EC["Promote real conversations<br/>into the golden set"]
    end

    subgraph L5["Loop 5 — Calibration (offline)"]
        CAL["Labels to thresholds<br/>Labels to eval metrics"]
    end

    SYS -->|"cited answer"| FB
    FB --> USER
    USER -->|"labels"| STORE[(Feedback store)]

    SYS -->|"ranked candidates"| CUR
    USER --> CUR
    CUR --> SYS

    SYS -->|"low confidence,<br/>ambiguity, failure"| RQ
    USER --> RQ
    RQ --> STORE

    STORE --> EC
    USER --> EC
    EC -->|"qa_pairs.jsonl"| EVAL[("eval/ dataset")]

    STORE --> CAL
    EVAL --> CAL
    CAL -->|"config change,<br/>never silent"| SYS
```

| Loop | Trigger | Human Cost | Produces |
|---|---|---|---|
| **1 — Inline feedback** | Every answer | 1 click, optional | Weak labels at high volume |
| **2 — Corpus curation** | Source discovery, failure | Already paid | Implicit relevance signal |
| **3 — Review queue** | System-detected uncertainty | 10–60s per item, batched | Strong labels at low volume |
| **4 — Eval curation** | Deliberate session | Minutes per example | Golden-set entries |
| **5 — Calibration** | Scheduled / on demand | Reading a report | Threshold decisions |

The loops are ordered by decreasing volume and increasing label quality. That ordering is the design: cheap noisy signal at the top funnels into expensive clean signal at the bottom, and only the bottom is allowed to change system behavior.

---

## 5. Loop Specifications

### 5.1 Loop 1 — Inline Answer Feedback

**Trigger:** every assistant message, always available, never blocking.

**Surfaces:**

| Control | Placement | Label Produced |
|---|---|---|
| Answer rating (👍 / 👎) | Message footer | `answer_rating ∈ {helpful, unhelpful}` |
| Rejection reason (optional, on 👎) | Chip row revealed after 👎 | `reason ∈ {wrong, unsupported, incomplete, missed_source, off_topic}` |
| Per-citation confirm / reject | On each citation chip, on hover | `citation_correct ∈ {true, false}` per `(claim, chunk_id)` |
| "This source should have been used" | Source panel, per source | `missed_source` negative-retrieval signal |

**Design constraints:**

- **Never modal, never required.** A feedback prompt that interrupts is a feedback prompt that gets dismissed reflexively, producing labels worse than none.
- **Citation-level feedback is the valuable one.** An answer-level 👎 tells you something is wrong; a rejected citation tells you *which chunk failed to support which claim* — a directly usable training/eval pair.
- **Prioritize collection where the system is unsure.** Citations already carrying `verified: false` get the confirm/reject control shown expanded rather than on hover. These are exactly the labels that resolve the verifier's own uncertainty.

**The high-value case:** a citation the verifier marked `verified: false` that the human confirms as correct is a *false positive of the verifier* — proof the threshold is too strict, which is Risk "citation verification is too strict" in `proposal.md` §12, converted from a worry into a measurement.

### 5.2 Loop 2 — Corpus Curation *(already designed)*

Already covered by G1/G3/G4 in §3. The only addition proposed here is **recording** rather than changing behavior:

- When a user rejects a deep-search result, store `(query, url, rank, selected=false)`. Over time this is a labeled dataset for the search reranking step in `design.md` §3.4 step 5.
- When a user deletes a source shortly after ingesting it, record it. Frequent early deletion of a given domain or file type is a parsing-quality signal.

No new UI. Purely instrumentation of decisions the user already makes.

### 5.3 Loop 3 — Review Queue

A batched work queue for decisions the system explicitly declines to make alone.

**Queue item types:**

| Type | Enqueued When | Human Decides | Default If Never Reviewed |
|---|---|---|---|
| `entity_merge` *(P8)* | Entity similarity falls in the ambiguous band (0.85–0.92) — see `architecture.md` §5.5 | Same entity or distinct? | Do not merge (conservative — a split graph is recoverable, an over-merged one is not) |
| `low_confidence_answer` | All citations below threshold, or retrieval returned < 2 chunks | Is the answer acceptable? Which source *should* have been used? | Answer already delivered with flags; review only produces labels |
| `ingestion_failure` | Job exhausted retries (`status = dead`) | Retry / re-parse with different loader / discard | Source stays failed, already surfaced in UI |
| `extraction_dispute` *(P8)* | Extracted relation whose evidence chunk fails verification | Keep or drop the relation | Drop (consistent with "ungrounded relations are never stored", `design.md` §6.4) |

**Critical property — the queue is never blocking.** Every item type has a safe default that applies immediately. The queue improves outcomes; it never gates them. If nobody ever opens it, the system behaves exactly as it does today. This is what makes HITL viable for a single-operator portfolio project rather than a staffing requirement.

That property is not a convention the code is asked to respect — it falls out of how gates are implemented. A pipeline applies the default *before* it is allowed to terminate, and terminating is the only thing it may do at a gate. §6 specifies the mechanism.

`entity_merge` replaces the `use_llm_adjudication` option in `EntityResolver` for high-stakes cases: LLM adjudication remains the automated default, and the queue captures the cases where a human disagreeing with the LLM is itself the most valuable label in the system.

### 5.4 Loop 4 — Eval Curation

The promotion pipeline from real usage to golden dataset. This is the loop the whole document exists to enable.

```mermaid
flowchart TD
    MSG["Assistant message<br/>with citations"] --> CAND{"Promotion candidate?"}

    CAND -->|"Explicit feedback received"| Q1[High priority]
    CAND -->|"Verifier and human disagreed"| Q1
    CAND -->|"Low confidence, no feedback"| Q2[Medium priority]
    CAND -->|"No signal"| SKIP["Not queued"]

    Q1 --> REVIEW["Curation view:<br/>question · answer · chunks used ·<br/>feedback received"]
    Q2 --> REVIEW

    REVIEW --> HUMAN{"Human action"}
    HUMAN -->|"Accept as-is"| WRITE
    HUMAN -->|"Edit expected answer<br/>or correct chunk IDs"| WRITE
    HUMAN -->|"Reject — bad question"| DISCARD["Discard"]

    WRITE["Append to<br/>eval/dataset/qa_pairs.jsonl"] --> DEDUP{"Near-duplicate<br/>of existing entry?"}
    DEDUP -->|Yes| MERGE["Merge, keep richer<br/>source_chunk_ids"]
    DEDUP -->|No| COMMIT["Commit with provenance:<br/>promoted_from_message_id"]
```

**Schema note:** promoted entries match the existing `qa_pairs.jsonl` format (`proposal.md` §8.2) exactly — `question`, `expected_answer`, `source_chunk_ids`, `notebook_id` — with two added fields: `origin ∈ {authored, promoted}` and `promoted_from_message_id`. Existing eval tooling reads them without changes.

**Why curation is manual and not automatic:** promoting a conversation the user rated 👍 directly into the golden set would encode the system's current behavior as ground truth. The eval set would then measure consistency with itself and improve monotonically while quality stagnates. A human writes or confirms the *expected* answer, independent of what the system produced.

### 5.5 Loop 5 — Calibration

Offline analysis converting collected labels into threshold decisions.

**Verifier calibration** — the concrete payoff. With citation-level labels, the verifier's confidence score can be plotted against human-judged correctness:

| Verifier Confidence Band | Human Says Correct | Interpretation |
|---|---|---|
| 0.90 – 1.00 | ~high | Safe to auto-accept |
| 0.75 – 0.90 | measured | The band the threshold sits in — pick from data, not from 0.75 as a round number |
| 0.60 – 0.75 | measured | Currently rejected; if humans mostly confirm these, the threshold is too strict |
| < 0.60 | ~low | Safe to flag |

The output is a threshold chosen from a calibration curve with a stated precision/recall tradeoff, replacing a constant chosen by convention. The same method applies to `merge_threshold` and to the reranker's `score_threshold`.

**Retrieval metrics from promoted data** — once `qa_pairs.jsonl` contains promoted real questions, the existing precision@k / recall@k / MRR pipeline (`proposal.md` §8.3) measures performance on the actual query distribution rather than the authored one. No new metric code is required; only the dataset changes.

---

## 6. Execution Mechanism — END-Based Gates

Everything above describes *where* humans sit. This section specifies *how* a running pipeline hands control to one, because the choice of mechanism is what makes the non-blocking property claimed in §5.3 true rather than aspirational.

### 6.1 The Rule

> **A pipeline never pauses for a human. It decides, records, and ends.**

WorkbookLM's pipelines are LangGraph `StateGraph`s (`architecture.md` §5.2). LangGraph ships a native pause primitive — `interrupt()` inside a node, a checkpointer persisting the suspended thread, `Command(resume=...)` to continue. **WorkbookLM does not use it.**

Instead a **gate node** does exactly three things, in this order:

1. **Apply the safe default** — the §5.3 default for this task type, written into the graph's own state.
2. **Record the decision point** — insert a `review_tasks` row carrying the domain facts a later run would need.
3. **Route to `END`** — the run terminates *successfully*, carrying both the defaulted result and a reference to the pending task.

```mermaid
flowchart LR
    N1[upstream node] --> GATE{"needs human<br/>judgment?"}
    GATE -->|no| N2[continue pipeline]
    GATE -->|yes| APPLY["1 · apply safe default"]
    APPLY --> REC["2 · INSERT review_tasks<br/>status = open"]
    REC --> E([3 · END])
    E --> OUT[/"result + pending_task_id<br/>already usable"/]

    REC -.->|"queued"| HUMAN((Human))
    HUMAN -.->|"minutes or days later"| RESOLVE["POST /review/tasks/{id}/resolve"]
    RESOLVE --> ENQ["enqueue corrective job"]
    ENQ --> NEWRUN["NEW graph run<br/>entered at resume_entry"]
```

The human's decision never re-enters the original run. It starts a fresh one.

### 6.2 Why Not `interrupt()`

The ordering in §6.1 is the entire argument.

Under `interrupt()`, the safe default is code sitting *after* the pause. A run that is never resumed never reaches it. "Every item type has a safe default that applies immediately" (§5.3) then depends on an implementer having remembered to duplicate that default on the pre-pause side, and on a suspended thread surviving in the checkpointer until someone acts.

Under an END gate the default is applied *before* the graph is permitted to terminate. A decision nobody ever reviews is indistinguishable at runtime from a system with no queue at all — which is exactly what §5.3 promises, now obtained structurally rather than by discipline.

Three further consequences, in descending order of weight:

| | `interrupt()` + checkpointer | END gate |
|---|---|---|
| **Ownership of pending state** | LangGraph checkpoint tables — a second, parallel store of application state | `review_tasks` in PostgreSQL behind `src/models/`, like every other piece of application state |
| **Refactor safety** | A suspended thread holds serialized graph state; renaming a state field strands every open thread | Rows hold domain facts. Graph internals stay free to change |
| **Request lifecycle** | A paused run is a live object awaiting a resume that may never arrive | Every request and every worker job runs to completion. Nothing is long-lived |

The first row is the binding one for this codebase: `software-architecture.md` §2 forbids `src/models/` from depending on `src/rag/`. A checkpointer inverts that rule — the persistence layer would hold serialized structures owned by the engine.

### 6.3 Two Classes of Gate

The four task types in §5.3 do not behave alike, and conflating them invites building a resume path where none may exist.

| Class | Task types | Resumed run? | What resolution changes |
|---|---|---|---|
| **Corrective** | `entity_merge`, `extraction_dispute`, `ingestion_failure` | Yes | Stored state — a merge is performed, a relation is written, a job is re-enqueued |
| **Label-only** | `low_confidence_answer` | No | Nothing at runtime. The answer shipped long ago; resolution produces labels for §5.5 and stops |

Label-only tasks are not gates in the §6.1 sense at all — they are observation points borrowing the same table, enqueued *after* a run completes rather than by a node inside it. Only corrective tasks carry a `resume_entry`.

### 6.4 What Is Not a Gate

The §3 inventory lists four human gates, but only two are in-run branches. Stated plainly, because the distinction decides where code goes:

| # | Gate | Mechanism |
|---|---|---|
| G1 | Source selection after deep search | **Already END-based.** Two endpoints: `/deep-search` ends a run and returns ranked candidates, `/deep-search/ingest` starts new work from the user's selection (`design.md` §3.4). The reference instance of this pattern, predating its naming |
| G2 | Unverified citations flagged | **Not a gate.** Post-hoc feedback on a completed answer — no branch, no task row |
| G3 | User-triggered retry after `dead` | **END gate, corrective class.** `ingestion_failure` task; default is that the source stays failed |
| G4 | Graph build opt-in | **Not a gate.** A precondition evaluated before a run starts, not a branch inside one |

**The retrieval pipeline is never gated.** Q&A is synchronous and token-streamed (`design.md` §5.3); a mid-pipeline gate would kill the stream mid-sentence. Uncertainty in Q&A is expressed through flagged citations (G2) and, after the fact, a `low_confidence_answer` observation — never through a pause.

### 6.5 The Resume Contract

A corrective task is resumable only if its row carries all three of:

| Field | Purpose | Failure if absent |
|---|---|---|
| `resume_entry` | Named graph node where the corrective run begins | Resuming code guesses an entry point and silently redoes or skips work |
| `payload_json` + `payload_version` | Domain facts sufficient to rebuild an initial state — **never a serialized graph state** | Coupling to engine internals: the trap §6.2 exists to avoid |
| `resolution_json` | The human's decision | Nothing to apply |

**Version mismatch expires; it does not adapt.** If a resuming worker does not recognize `payload_version`, the row moves to `expired` and leaves the queue. A stale row is worth less than the risk of reinterpreting fields whose meaning has changed. This is affordable *only because* every task type had a safe default applied at gate time — an expired row costs a label, never a correct outcome.

**Resume is asynchronous.** `POST /review/tasks/{id}/resolve` validates, writes `resolution_json`, and enqueues an ARQ job; the corrective run executes on a worker (`architecture.md` §5.4). The endpoint returns without waiting. A corrective run may redo real work — re-resolving entities, re-parsing a document — and that belongs on the existing job infrastructure, not inside an HTTP request.

**Resolution is idempotent by construction.** The handler moves the row `open → resolved` in a single conditional `UPDATE ... WHERE status = 'open'`, and only the transaction whose update actually affected a row enqueues the corrective job. Two concurrent resolves, or one retried request, cannot produce two merges.

### 6.6 The Cost, Stated Plainly

Work performed before a gate is discarded. The corrective run rebuilds what it needs from `payload_json` and repeats any intermediate steps between `resume_entry` and the gate.

That is the price of holding no mid-graph state, and it is worth paying here because gates sit at points where upstream work is cheap to redo — an entity-pair comparison, one relation's verification — and fire on a small fraction of runs. Where that stops being true, because a gate ends up downstream of an expensive extraction, the fix is to move the gate earlier rather than to introduce a checkpointer.

---

## 7. The Governing Constraint

> **Human feedback never silently changes retrieval or generation behavior.**

Feedback is written to a store, analyzed offline, and turned into an explicit configuration or code change that is evaluated before it ships. There is no online learning path, no automatic threshold drift, no reweighting of chunks based on thumbs.

Three reasons, in order of importance:

1. **Reproducibility.** If feedback mutates retrieval continuously, an eval run measures a system that no longer exists by the time the report is read. Every quality claim becomes unfalsifiable — the exact failure this project was built to avoid.
2. **Feedback is biased.** Users rate answers they read, on questions they thought to ask, in notebooks they curated. Optimizing directly on that signal optimizes for a distribution that drifts away from correctness.
3. **Adversarial and accidental noise.** A single-user portfolio system has no defense against a mis-click becoming a training signal, and building one is not worth the complexity.

**What this rules out:** thumbs-based chunk boosting, automatic threshold adjustment, per-user model adaptation, feedback-weighted reranking.

**What this permits:** every change the labels justify — applied deliberately, measured against the eval set, and recorded.

---

## 8. Data Model

New tables, following the conventions in `architecture.md` §4.1 (UUID PKs, timezone-aware timestamps).

#### message_feedback

| Column | Type | Notes |
|---|---|---|
| id | UUID | PK |
| message_id | UUID | FK → chat_messages.id, CASCADE |
| rating | ENUM('helpful','unhelpful') | NOT NULL |
| reason | ENUM('wrong','unsupported','incomplete','missed_source','off_topic') | NULLABLE, only on `unhelpful` |
| comment | TEXT | NULLABLE, free text |
| created_at | TIMESTAMP(tz) | NOT NULL |

**Unique:** `(message_id)` — one rating per message; re-rating updates in place.

#### citation_feedback

| Column | Type | Notes |
|---|---|---|
| id | UUID | PK |
| message_id | UUID | FK → chat_messages.id, CASCADE |
| claim_index | INTEGER | The citation's `ordinal` in `chat_citations` (D34) |
| chunk_id | VARCHAR(64) | The cited chunk — the join key to Qdrant and Neo4j |
| human_verdict | ENUM('supports','does_not_support','unsure') | NOT NULL |
| verifier_confidence | FLOAT | **Snapshot at feedback time** |
| verifier_verdict | BOOLEAN | **Snapshot at feedback time** |
| created_at | TIMESTAMP(tz) | NOT NULL |

The two snapshot columns are the reason this table earns its place. Storing the verifier's opinion *alongside* the human's, at the moment of judgment, is what makes calibration possible later — without it, a threshold change would retroactively invalidate every label.

#### review_tasks

| Column | Type | Notes |
|---|---|---|
| id | UUID | PK |
| task_type | ENUM('entity_merge','low_confidence_answer','ingestion_failure','extraction_dispute') | NOT NULL |
| notebook_id | UUID | FK → notebooks.id, CASCADE |
| payload_json | JSONB | **Domain facts only** — candidate entity pair, message ref, job ref. Never a serialized graph state (§6.5) |
| payload_version | SMALLINT | NOT NULL, default 1. An unrecognized version expires the row rather than reinterpreting it |
| resume_entry | VARCHAR(64) | NULLABLE — named graph node where the corrective run begins. NULL for label-only types (§6.3) |
| status | ENUM('open','resolved','dismissed','expired') | default 'open' |
| resolution_json | JSONB | NULLABLE — the human's decision |
| priority | SMALLINT | Higher = surfaced first |
| created_at / resolved_at | TIMESTAMP(tz) | |

**Index:** `(status, priority DESC, created_at)` — the queue read path.

`payload_version` and `resume_entry` are what make this table a resume log rather than just a to-do list. Their design rationale is §6.5; the short version is that a row must be interpretable by code that did not exist when the row was written, or it must refuse to be interpreted at all.

#### eval_candidates

| Column | Type | Notes |
|---|---|---|
| id | UUID | PK |
| message_id | UUID | FK → chat_messages.id |
| priority | SMALLINT | From the §5.4 rules |
| status | ENUM('pending','promoted','discarded') | default 'pending' |
| promoted_entry_json | JSONB | NULLABLE — the curated qa_pairs entry |
| created_at / reviewed_at | TIMESTAMP(tz) | |

All four tables hold **application state**, so they live in PostgreSQL behind `src/models/` and are never touched by `src/rag/` — consistent with the dependency rule in `software-architecture.md` §2.

---

## 9. API Surface

Following the conventions in `architecture.md` §6.1, prefix `/api/v1`. The Role column uses the same vocabulary as `architecture.md` §6.1: `owner` means owner-or-admin, and an admin reaching another user's resource writes an `admin_actions` row.

| Method | Path | Role | Description | Response |
|---|---|---|---|---|
| POST | `/messages/{id}/feedback` | owner | Rate an answer | 204 |
| DELETE | `/messages/{id}/feedback` | owner | Withdraw a rating | 204 |
| POST | `/messages/{id}/citations/{index}/feedback` | owner | Confirm or reject one citation | 204 |
| POST | `/notebooks/{id}/sources/{source_id}/missed` | owner | Flag a source that should have been retrieved | 204 |
| GET | `/review/tasks` | admin | Open review queue, filterable by type | 200 + ReviewTask[] |
| POST | `/review/tasks/{id}/resolve` | admin | Submit a decision; enqueues the corrective run for corrective types (§6.3) | 202 + ReviewTask |
| POST | `/review/tasks/{id}/dismiss` | admin | Skip without deciding | 204 |
| GET | `/eval/candidates` | admin | Promotion queue | 200 + EvalCandidate[] |
| POST | `/eval/candidates/{id}/promote` | admin | Write a curated entry to the golden set | 201 |
| GET | `/hitl/metrics` | admin | Label yield, agreement rate, queue depth | 200 + HitlMetrics |

**The split down that column is the honest boundary between the two halves of this document.** Feedback is something a user gives about their own answer, so it is scoped by ownership like everything else under a notebook. Curation is something a *curator* does — deciding what enters the golden set is deciding what the project's quality numbers mean, and that is not a per-notebook permission. It runs on `require_admin`.

That has a consequence §5.4 already implies and should say plainly: promoting a candidate means an admin reads a user's question, their answer, and the chunks behind it. The audit trail (`architecture.md` D19) covers it, and it is one more reason promotion requires a human-authored expected answer rather than a one-click accept.

`resolve` returns **202, not 200**, and the distinction is load-bearing: the response means *the decision is recorded*, not *the decision is applied*. For corrective task types the graph run that acts on it happens on a worker afterwards (§6.5). A resolve that returns 202 and whose corrective job later fails leaves the row `resolved` with the safe default still in force — degraded, never inconsistent.

All feedback endpoints are **fire-and-forget from the frontend's perspective**: 204, no body, failures logged and swallowed client-side. A feedback POST that fails must never surface an error — the user did the system a favor and should not be shown a stack trace for it.

---

## 10. Metrics for the HITL System Itself

A feedback system with no feedback on itself is a well-intentioned data graveyard.

| Metric | Definition | Why It Matters |
|---|---|---|
| **Label yield** | Citations labeled ÷ citations shown | Below ~2%, the surfaces are too hidden or too tedious |
| **Verifier–human agreement** | Agreement between `verifier_verdict` and `human_verdict` | *The single most important number here.* Directly measures whether automated verification is trustworthy |
| **False-strict rate** | `verified=false` ∧ human says `supports` | Quantifies the "verification too strict" risk from `proposal.md` §12 |
| **False-lenient rate** | `verified=true` ∧ human says `does_not_support` | Hallucinations passing verification — the failure that matters most |
| **Queue depth / age** | Open tasks, oldest open task | Growing without bound means the queue is not worth maintaining |
| **Eval set growth** | Promoted entries per month | Is the flywheel actually turning |
| **Promotion rate** | Promoted ÷ candidates reviewed | Very low means the candidate rules are miscalibrated |

Agreement rate deserves emphasis: if it is high, the verifier is trustworthy and human review can be sampled rather than exhaustive. If it is low, the automated grounding guarantee — the project's central claim — is weaker than the architecture asserts, and that is worth knowing regardless of how uncomfortable it is.

---

## 11. Failure Modes

| Failure Mode | Consequence | Mitigation |
|---|---|---|
| Nobody uses the feedback controls | No labels; thresholds stay guesses | Measure label yield from day one; controls default to visible on low-confidence citations where they matter most |
| Review queue grows unbounded | Guilt-inducing backlog, then abandonment | Every item has a safe default and an `expired` status; queue is explicitly non-blocking |
| Feedback is systematically biased | Calibration overfits to one user's habits | Constraint §7 keeps feedback out of the runtime path; promoted eval entries require an independently written expected answer |
| Labels invalidated by a threshold change | Historical labels become unusable | `citation_feedback` snapshots the verifier's confidence and verdict at judgment time |
| Curation encodes system output as truth | Eval measures self-consistency, quality stagnates | §5.4 requires human-authored expected answers; `origin` field keeps promoted and authored entries separable in analysis |
| Feedback UI adds latency or errors | Degrades the primary experience | Fire-and-forget endpoints; client-side failures swallowed |
| Corrective run fails after a decision is recorded | Human judgment collected but never applied | Resolution is persisted before the job is enqueued; ARQ retries the corrective job like any other, and the safe default remains in force meanwhile (§6.5) |
| `payload_json` schema drifts under rows already open | Old rows silently misread by newer code | `payload_version` mismatch moves the row to `expired`; it is never reinterpreted (§6.5) |
| A gate is placed downstream of expensive work | Every resolution redoes costly extraction | Move the gate earlier. Introducing a checkpointer to preserve mid-run state is explicitly not the remedy (§6.6) |

---

## 12. Phasing

| Phase | Scope | Rationale |
|---|---|---|
| **9a — Capture** *(fold into Phase 5)* | `message_feedback` + `citation_feedback` tables, feedback endpoints, inline UI controls, Loop 2 instrumentation | Cheap, and the eval framework is being built anyway. Collecting labels early is worth far more than the feature costs — labels cannot be collected retroactively |
| **9b — Act** *(after Phase 5)* | `eval_candidates`, promotion pipeline, calibration report, `/hitl/metrics` | Only useful once enough labels exist |
| **9c — Review queue** *(with or after Phase 8)* | `review_tasks`, gate nodes and the resume path (§6), queue UI, `entity_merge` and `extraction_dispute` types | The two highest-value task types are Phase 8 concepts |

Nothing in 9a or 9b requires a gate node: `low_confidence_answer` is label-only (§6.3), and G1/G3 are already END-shaped today. The mechanism in §6 becomes real code only in 9c, alongside the first corrective task types.

**Phase 9a is the load-bearing one.** Every day the system runs without capture is labeled data permanently lost. The remainder can wait; capture cannot.

---

## 13. Where to Read Next

| For… | Read |
|---|---|
| Why pipelines end instead of pausing | §6, and `architecture.md` D21 |
| The LangGraph pipelines gates live in | `architecture.md` §5.2, §5.5 |
| The evaluation framework HITL feeds | `proposal.md` §8 |
| Citation verification internals and the 0.75 threshold | `architecture.md` §5.3, `design.md` §6.3 |
| Entity resolution and the ambiguous band | `architecture.md` §5.5, `design.md` §6.4 |
| Existing human gates in the use case flows | `design.md` §3.4 (source selection), §3.5 alt-flow 3d (unverified citations) |
| Where these tables sit relative to the engine | `software-architecture.md` §2 |
| Chat message and citation schemas | `architecture.md` §4.1 |

---

*The measure of this design is not how much feedback it collects, but how many hardcoded constants it eventually replaces with a measured value.*
