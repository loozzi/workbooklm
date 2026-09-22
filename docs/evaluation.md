# WorkbookLM — Evaluation Design

> **Version:** 1.0
> **Author:** Nguyen Quang Thao
> **Date:** August 2026
> **Parent Documents:** Project Proposal v1.1, High-Level Architecture v1.0
> **Status:** Living Document — Phase 5

---

## 1. Purpose & Audience

`proposal.md` §8 states that evaluation is first-class and lists five metrics with targets. This document is the specification behind that claim: how ground truth is defined, how each metric is computed, how experiments are run so their results mean something, and what the framework cannot tell you.

Written for whoever implements `eval/` and for anyone who has to defend a quality claim about this system.

**Position in the document set:**

| Document | Question |
|---|---|
| `proposal.md` §8 | What we measure and what the targets are |
| **`evaluation.md`** ← you are here | How we measure it, and how much to trust the number |
| `hitl.md` | Where the labels come from |
| `architecture.md` | Component internals under test |

---

## 2. What Is Actually Being Measured

A RAG system fails in two independent places, and a single end-to-end score cannot tell them apart. If an answer is wrong, either the right evidence never reached the model, or the model had it and failed to use it. These require opposite fixes.

The framework therefore measures three layers separately:

```mermaid
flowchart LR
    Q["Question"] --> R["Retrieval"]
    R -->|"chunks"| G["Generation"]
    G -->|"answer + citations"| V["Verification"]
    V --> A["Final answer"]

    R -.->|"Precision@k · Recall@k · MRR<br/>Retrieval ceiling"| M1["Layer 1<br/>Did the evidence arrive?"]
    G -.->|"Answer correctness<br/>Abstention behavior"| M2["Layer 2<br/>Was it used correctly?"]
    V -.->|"Citation faithfulness<br/>False-strict / false-lenient"| M3["Layer 3<br/>Was the check honest?"]
```

**The derived number that matters most is the retrieval ceiling** — the fraction of questions whose required evidence appears in the top-k passed to the model. Answer correctness can never exceed it. Reporting correctness without the ceiling alongside it invites months spent on prompt engineering when the actual defect is chunking.

---

## 3. Dataset Design

### 3.1 A defect in the current schema

The schema in `proposal.md` §8.2 anchors ground truth to chunk IDs:

```json
"source_chunk_ids": ["src_001_chunk_12", "src_001_chunk_13"]
```

Chunk IDs are `uuid5(source_id + chunk_index)` (`architecture.md` §11, D4). Chunk index is a function of chunking strategy. **So changing chunk size, overlap, or splitter invalidates every label in the dataset** — precisely when the eval set is most needed, because comparing chunking strategies is its primary stated use (`proposal.md` §8.4).

**Fix: anchor ground truth to character spans in the source document, and resolve spans to chunks at evaluation time.**

```json
"evidence": [
  {"source_id": "uuid", "char_start": 4520, "char_end": 5180},
  {"source_id": "uuid", "char_start": 9010, "char_end": 9240}
]
```

A retrieved chunk counts as relevant if its `[char_start, char_end)` range overlaps an evidence span by at least `min_overlap_chars` (default 50). Chunks already carry `char_start` / `char_end` in their Qdrant payload (`architecture.md` §4.2), so no new data is required — only a resolution step in the harness. Labels then survive any re-chunking, and the same dataset can score two chunking strategies fairly.

**What the offsets index.** Both `evidence` spans and chunk ranges are offsets into the document's **canonical text**, `LoadedDocument.canonical()`: every `block.text` verbatim, in order, joined by `"\n\n"`. It depends only on the loader, so with a deterministic loader and a frozen corpus it is the same string under every chunker — which is what makes a label survive re-chunking. Chunkers record each chunk's `[char_start, char_end)` while cutting it, never afterwards with `canonical.find(chunk.text)`: a re-joined chunk is not a substring of the source, and repeated text (running headers, a table header repeated on each piece) would resolve to the wrong occurrence. A chunk's range covers its source, not its exact text — a table piece's repeated caption and header are not inside it; carried-over overlap is. Mark spans with `scripts/test/canonical_text.py`, which prints the canonical text with offsets and lists every occurrence of a phrase.

`source_chunk_ids` is retained as a cached, derived convenience field, regenerated whenever the chunking config changes. It is never the source of truth.

### 3.2 Entry schema

```json
{
  "id": "eval_0042",
  "question": "What is the maximum batch size for the embedding API?",
  "expected_answer": "The maximum batch size is 2048 items per request.",
  "answer_type": "factoid",
  "support_mode": "any",
  "evidence": [{"source_id": "uuid", "char_start": 4520, "char_end": 5180}],
  "notebook_id": "eval_notebook_001",
  "origin": "authored",
  "promoted_from_message_id": null,
  "tags": ["pdf", "table"]
}
```

### 3.3 `support_mode` — one recall formula does not fit both

| Mode | Meaning | Recall Semantics |
|---|---|---|
| `any` | Several passages each independently answer the question | Success if **at least one** evidence span is retrieved |
| `all` | The answer requires combining passages | Success measured as the **fraction** of required spans retrieved |

Scoring a single-hop question with `all` semantics punishes the retriever for not returning three paraphrases of the same fact. Scoring a multi-hop question with `any` semantics gives full credit for finding one third of the chain. Most published RAG evaluations pick one and apply it everywhere; separating them is what makes the multi-hop numbers in Phase 8 meaningful.

### 3.4 Stratification

The dataset is not a bag of questions. Every reported metric is broken down by `answer_type`, because the strata behave differently and an aggregate hides that.

| `answer_type` | Target Share | What It Stresses |
|---|---|---|
| `factoid` | ~40% | Baseline retrieval precision; short exact answers |
| `multi_hop` | ~25% | Cross-chunk and cross-source assembly. Vector-only retrieval is expected to underperform here — this is the stratum Phase 8 targets |
| `thematic` | ~15% | Corpus-level synthesis; summarization quality |
| `unanswerable` | ~20% | Abstention (see §3.5) |

### 3.5 Unanswerable questions are not optional

20% of the dataset consists of questions that are plausible for the corpus but **not answerable from it** — a fact from an adjacent domain, a detail the documents omit, a question about a source deliberately excluded from the eval notebook.

Without this stratum, every metric rewards confident answering. A system that fabricates fluently scores identically to one that is correctly cautious, because both always produce an answer and the graders only check answerable cases. Since this project's central claim is groundedness, not measuring the failure mode that most directly contradicts it would be a hole in the evidence.

Expected behavior is defined in `design.md` §3.5, alt-flow 3b: state that the sources do not contain the information. Scoring is in §4.3.

### 3.6 Sizing and the eval corpus

**Target: 100–150 entries** across a **frozen eval notebook** of 8–12 documents covering all three source types, including at least one PDF with tables and one with multi-column layout.

The corpus is frozen and versioned: same files, same bytes, checked in or content-hashed. Comparing two configs against different corpora measures nothing. Corpus changes bump a `corpus_version` recorded in every result file.

On size — 120 questions is enough to detect a large effect and not enough to detect a small one. §8.3 states what that means numerically rather than pretending the limit does not exist.

### 3.7 Provenance

`origin` separates hand-authored entries from those promoted out of real usage via the HITL pipeline (`hitl.md` §5.4). Metrics are reported for both the full set and the authored-only subset, because the two distributions differ and mixing them silently would make a growing dataset look like a changing system.

---

## 4. Metric Definitions

Let `R_k` be the ordered top-k chunks returned by retrieval, `E` the evidence spans, and `rel(c)` true iff chunk `c` overlaps some span in `E` by ≥ `min_overlap_chars`.

### 4.1 Retrieval

| Metric | Definition | Notes |
|---|---|---|
| **Precision@k** | `|{c ∈ R_k : rel(c)}| / k` | Denominator is `k`, not `|R_k|` — a retriever returning 3 chunks when 5 were requested is penalized, because that is a real failure |
| **Recall@k** (`support_mode = all`) | `|spans covered by R_k| / |E|` | A span is covered if any retrieved chunk overlaps it |
| **Hit@k** (`support_mode = any`) | `1` if any span covered, else `0` | Reported separately from `all`-mode recall; never averaged together |
| **MRR** | `mean(1 / rank of first relevant chunk)`, `0` if none | Rank is 1-indexed |
| **nDCG@k** | Standard, binary gains | Secondary. Reported but not gated — with binary relevance it adds little over MRR |
| **Retrieval ceiling@k** | Fraction of answerable questions where retrieval succeeded (`all`: full coverage; `any`: hit) | **The upper bound on answer correctness.** See §5 |

Reported at k = 5 and k = 10. k=5 is what generation actually receives (`rerank_top_k`); k=10 shows headroom available from a better reranker.

### 4.2 Generation

| Metric | Definition | Method |
|---|---|---|
| **Answer correctness** | Does the answer convey the expected answer's facts? | LLM-as-judge, rubric in §6, scored 0/0.5/1 |
| **Citation faithfulness** | Fraction of `(claim, cited_chunk)` pairs where the chunk genuinely supports the claim | LLM-as-judge over pairs |
| **Citation coverage** | Fraction of factual claims carrying at least one citation | Deterministic — claim segmentation plus a lookup |
| **Unsupported claim rate** | Claims with no citation, or whose every citation fails faithfulness | The hallucination proxy; the number to report when asked "does it hallucinate?" |

Faithfulness here judges the *answer's* citations. It is distinct from the runtime `CitationVerifier` (`architecture.md` §5.3), which uses cheap embedding similarity. §7.4 covers the relationship — grading the grader.

### 4.3 Abstention

Computed over the `unanswerable` stratum and its complement:

| Metric | Definition | Target |
|---|---|---|
| **Correct abstention rate** | Of `unanswerable` questions, fraction where the system declined | ≥ 0.85 |
| **False abstention rate** | Of answerable questions, fraction where it declined anyway | ≤ 0.05 |
| **Fabrication rate** | Of `unanswerable` questions, fraction answered with ≥ 1 confident claim | ≤ 0.10 |

Abstention is detected by the judge, not by string matching on "I don't know" — the phrasing varies and matching it would be trivially gameable by prompt wording.

### 4.4 Operational

Recorded on every run so quality changes are never evaluated without their cost: `p50` / `p95` latency for `condense_ms` (0 on single-turn items), `rewrite_ms`, `embed_ms` (query encoding), `search_ms` (Qdrant only), `rerank_ms`, `generate_ms`; total tokens in/out; estimated USD; and for Phase 8, `graph_traverse_ms` and extraction cost per document.

A configuration that gains 0.02 precision for 3× latency is a regression. Only reporting both makes that visible.

---

## 5. The Retrieval Ceiling

```
answer correctness  ≤  retrieval ceiling@5
```

Any gap between them is generation's fault; the ceiling itself is retrieval's fault. This single decomposition tells you which half of the system to work on, and it is the first table in every report:

| Stratum | Ceiling@5 | Correctness | Gap | Read As |
|---|---|---|---|---|
| factoid | 0.88 | 0.84 | 0.04 | Healthy — generation nearly saturates what it is given |
| multi_hop | 0.51 | 0.44 | 0.07 | **Retrieval-bound.** Prompt work is wasted here; this is the Phase 8 case |
| thematic | 0.72 | 0.49 | 0.23 | **Generation-bound.** Evidence is arriving and being wasted |

The numbers above are illustrative of how the table is read, not measured results.

---

## 6. LLM-as-Judge Protocol

Three of the metrics depend on a model grading a model. That is acceptable only with the following controls.

| Control | Rule | Reason |
|---|---|---|
| **Different model than generation** | Judge must not be the model under test | Self-preference bias — models rate their own outputs higher |
| **Pinned model version** | Exact version string recorded in every result file | A silent provider-side model update otherwise looks like a quality change |
| **Temperature 0** | Always | Reproducibility |
| **Rubric, not a vibe** | Explicit 0 / 0.5 / 1 criteria in the prompt | "Is this good?" is not a measurement |
| **Reference-based** | Judge sees the expected answer, and for faithfulness only the claim and cited chunk | Reduces the judgment to a comparison, which models do far more reliably than open assessment |
| **Order randomization** | In any A/B comparison, randomize presentation order | Position bias |
| **No chain-of-thought in the score field** | Reasoning separate from verdict | Keeps parsing deterministic |

**Rubric — answer correctness:**

| Score | Criterion |
|---|---|
| 1.0 | Conveys all facts in the expected answer; no contradictions. Extra correct detail is fine |
| 0.5 | Partially correct — some facts present, others missing. No contradictions |
| 0.0 | Contradicts the expected answer, or omits its substance, or abstains when an answer exists |

**Judge validation.** A judge is itself an instrument and needs calibration. On a 30-example sample, human labels are collected and agreement with the judge is measured. Below ~0.85 agreement the judge is not fit for gating decisions and either the rubric or the judge model changes. Those human labels come from the HITL surfaces in `hitl.md` §5.1 — the two systems are the same measurement effort seen from two ends.

---

## 7. Harness Architecture

### 7.1 Layout

Extends the existing structure in `architecture.md` §3:

```
eval/
├── dataset/
│   ├── qa_pairs.jsonl          Main set, stratified
│   ├── multihop_qa.jsonl       Phase 8 slice
│   └── corpus/                 Frozen documents + manifest with content hashes
├── metrics/
│   ├── retrieval.py            precision, recall, hit, MRR, nDCG, ceiling
│   ├── faithfulness.py         Citation + answer judging
│   ├── abstention.py           §4.3
│   └── resolve.py              Evidence spans → chunk IDs (§3.1)
├── judge/
│   ├── rubrics.py              Prompt templates
│   └── client.py               Pinned model, temp 0, retry; wraps services/llm LLMClient
├── run_eval.py                 Entrypoint
├── compare.py                  Paired comparison + bootstrap CI
└── results/                    Versioned result JSON
```

### 7.2 How it invokes the system

`run_eval.py` imports from `src/rag/` and calls `RetrievalPipeline` and `GenerationService` directly. No HTTP, no database, no queue.

This is the load-bearing test of the dependency rule in `software-architecture.md` §2: if the harness ever needs a running API or a live PostgreSQL, the engine boundary has leaked and the eval numbers no longer describe the same code the API runs.

Cost is collected the same way the API collects it, and this is a small proof that the seam is real. `run_eval.py` constructs a `ListUsageSink` (`architecture.md` §8.3) and passes it into the pipeline and into the judge client; every LLM call — rewrite, generation, and judging alike — lands in it. Where the API drains that sink into the `llm_calls` table, the harness drains it into the run's result file. Same engine, same accounting code, different destination, no database.

### 7.3 Determinism

Temperature 0 everywhere; fixed seeds; embeddings cached on disk keyed by `(model, text_hash)`; the frozen corpus ingested once into a dedicated Qdrant collection per config, reused across runs; and pinned versions for every model, recorded in the output. Two runs of the same config on the same corpus must produce identical retrieval metrics — if they do not, something nondeterministic is in the pipeline and must be found before any comparison is trusted.

### 7.4 Grading the runtime verifier

The harness re-scores the runtime `CitationVerifier` against the judge:

| Quantity | Meaning |
|---|---|
| Verifier–judge agreement | Is the cheap embedding check a usable proxy for the expensive one? |
| False-strict rate | `verified=false` where the judge says supported — valid claims being flagged |
| False-lenient rate | `verified=true` where the judge says unsupported — hallucinations passing |

This produces the calibration curve for `similarity_threshold` from the model side, exactly as `hitl.md` §5.5 produces it from the human side. Where the two disagree, the human labels win.

---

## 8. Experiment Protocol

### 8.1 Rules

1. **One variable per experiment.** Chunk size *or* reranker, never both. Two changes with a net gain of zero teach nothing.
2. **Same corpus, same dataset, same corpus_version.** Enforced by the harness, which refuses to compare result files whose corpus hashes differ.
3. **Baseline is a committed artifact**, not a memory. `eval/results/baseline.json` is checked in and updated only deliberately.
4. **Paired comparison.** Both configs run over the identical question list; comparison is on per-question deltas.
5. **Report cost and latency with quality.** Always.

### 8.2 Result file

```json
{
  "run_id": "2026-08-14T09:12:00Z",
  "config_name": "semantic_chunking_v2",
  "corpus_version": "sha256:ab12…",
  "dataset_version": "sha256:cd34…",
  "models": {"embedding": "nomic-embed-text", "llm": "gpt-4o-mini",
             "reranker": "rerank-english-v3.0", "judge": "claude-sonnet-4-5"},
  "config": { "...full RetrievalConfig and ChunkConfig..." },
  "metrics": {
    "overall": {"precision_at_5": 0.71, "recall_at_10": 0.83, "mrr": 0.77,
                "ceiling_at_5": 0.80, "answer_correctness": 0.76,
                "citation_faithfulness": 0.91, "unsupported_claim_rate": 0.06},
    "by_answer_type": {"factoid": {}, "multi_hop": {}, "thematic": {}, "unanswerable": {}}
  },
  "operational": {"p50_total_ms": 3200, "p95_total_ms": 7400},
  "cost": {
    "pricing_version": "2026-08-01",
    "total_usd": "0.8734",
    "unpriced_calls": 0,
    "by_operation": {
      "query_rewrite": {"calls": 120, "input_tokens":  24000, "output_tokens":  6000, "usd": "0.0072"},
      "generate":      {"calls": 120, "input_tokens": 310000, "output_tokens": 48000, "usd": "0.4930"},
      "judge":         {"calls": 520, "input_tokens": 186000, "output_tokens": 21000, "usd": "0.3732"}
    }
  },
  "per_question": [{"id": "eval_0042", "...": "..."}]
}
```

`cost` is measured, not estimated — it is the drained `UsageSink` for the run (§7.2), the same records the API would have written to `llm_calls`. Splitting it by operation is what makes it actionable: judging is frequently the largest line, and it is a property of the harness rather than of the system being measured, so a rising total means different things depending on which row moved. `per_question` carries its own `usd` field for the same reason aggregates are never enough.

`per_question` is what makes the run debuggable. Aggregates say a change helped; per-question deltas say *which* questions it helped and let you read the three that got worse.

### 8.3 Significance, honestly

With n ≈ 120, the 95% confidence interval on a proportion near 0.7 is roughly **±0.08** — so an isolated precision@5 of 0.71 vs 0.74 is noise.

Paired comparison is substantially tighter, because per-question outcomes are correlated between configs. `compare.py` therefore reports a **bootstrap confidence interval on the paired delta** (10,000 resamples), not two independent intervals.

Reporting rule: **a delta whose 95% CI includes zero is reported as "no detected effect", never as an improvement.** For interview purposes, "we could not detect a difference at this sample size" is a stronger answer than a point estimate presented without one.

---

## 9. Regression Gates

Applied before any change to retrieval, chunking, prompts, or model selection is merged.

| Gate | Condition | On Failure |
|---|---|---|
| **Hard — faithfulness** | `citation_faithfulness` drops > 0.02 below baseline | Block. This is the project's core claim |
| **Hard — fabrication** | `fabrication_rate` rises above 0.10 | Block |
| **Hard — determinism** | Retrieval metrics differ across two identical runs | Block; investigate before any comparison |
| **Soft — precision@5** | Drops > 0.03 with CI excluding zero | Requires a written justification in the PR |
| **Soft — latency** | `p95` rises > 25% | Requires justification |
| **Informational** | Everything else | Reported, not gated |

Gates are asymmetric on purpose: correctness of grounding is blocking, ranking quality is negotiable. A slightly worse ranking is a worse product; a confidently wrong citation is a broken promise.

---

## 10. Cost & Runtime Budget

Per full run at n = 120, with generation and judging on a small cloud model:

| Item | Estimate |
|---|---|
| Retrieval calls | ~$0 (local embeddings, cached) |
| Generation | 120 answers |
| Judging | ~120 correctness + ~400 citation pairs |
| **Total per run** | **~$0.50 – 1.50** |
| Wall clock | ~8–15 min at concurrency 5 |

Cheap enough to run on every meaningful change, which is the entire point — an eval suite that costs $20 and an hour gets run monthly and stops influencing decisions. Ingestion of the frozen corpus is done once per chunking config and cached, so most runs skip it.

The table above is the budget the design was sized against. Every run also reports what it *actually* spent, broken down by operation, in the `cost` block of its result file (§8.2) — so the budget is checkable rather than aspirational, and a run that quietly triples in price because a prompt grew shows up as a number instead of as a surprise on the monthly bill. If measured cost drifts far above this envelope, that is a finding about the pipeline, not a reason to edit the table.

---

## 11. Phase 8 — Graph Evaluation

The graph layer's evaluation plan and its kill criterion are specified in `proposal.md` §9.6. What this document adds:

- The A/B is `retrieval_mode = "vector"` vs `"hybrid"`, one variable, paired, on the identical dataset.
- The decisive stratum is `multi_hop`; the guard stratum is `factoid`, which must not regress.
- Extraction cost per document and added query latency are reported beside the quality delta, since the kill criterion trades one against the other.
- The `all` support mode of §3.3 is what makes multi-hop recall mean "assembled the chain" rather than "found part of it".

---

## 12. Known Limitations

Stated plainly, because a framework whose limits are undocumented invites over-claiming.

| Limitation | Effect | Partial Mitigation |
|---|---|---|
| **Single annotator** | Ground truth reflects one person's judgment of relevance; no inter-annotator agreement exists | HITL labels from real usage add a second perspective over time (`hitl.md` §5.4) |
| **n ≈ 120** | Only large effects are detectable | Paired bootstrap CIs; report "no detected effect" honestly |
| **Judge is a model** | Correlated failure modes with the system under test | Different model family, pinned version, rubric, validated against human labels (§6) |
| **Frozen corpus** | Results describe this corpus, not all documents | Corpus chosen to span source types and layout difficulty; conclusions stated as corpus-scoped |
| **Binary relevance** | A partially useful chunk scores as irrelevant | Span-overlap threshold softens the edge; nDCG reported for a graded view |
| **English-only** | Nothing is known about other languages | Stated, not solved, in portfolio scope |

The correct summary of any result from this framework is "on this corpus, at this sample size, with this judge" — and a claim that omits those qualifiers is overstated.

---

## 13. Where to Read Next

| For… | Read |
|---|---|
| Metric targets and the original framing | `proposal.md` §8 |
| Where human labels come from | `hitl.md` §5.1, §5.4, §5.5 |
| Verifier internals and thresholds | `architecture.md` §5.3, `design.md` §6.3 |
| Why the harness must not need a server | `software-architecture.md` §2.2 |
| Graph A/B motivation and kill criterion | `proposal.md` §9.6 |
| Chunk payload fields used for span resolution | `architecture.md` §4.2 |

---

*A metric with no confidence interval is an opinion with a decimal point.*
