# Project Skeleton — Design

> **Date:** 2026-08-16
> **Status:** Approved
> **Related:** `docs/architecture.md` §3 (Module Structure)

---

## 1. Goal

Create the directory tree for WorkbookLM as directories and zero-byte files, so the
codebase layout exists before Phase 1 implementation begins. This is a map, not a
foundation: nothing is importable, nothing runs.

## 2. Scope

**In scope:** `src/`, `eval/`, `scripts/`, `tests/` — the trees specified in
`architecture.md` §3.

**Out of scope, and why:**

| Excluded | Reason |
|---|---|
| `src/rag/graph/`, `src/workers/graph_worker.py`, `src/api/routes/graph.py` | Phase 8. Empty files would sit unused for months. |
| `frontend/` | `architecture.md` §3 specifies no frontend layout; inventing one now is a design decision, not a transcription. |
| `pyproject.toml`, `docker-compose.yml`, `Dockerfile`, `.env.example`, `.gitignore`, `alembic/` | Packaging and infrastructure belong with Phase 1, when they can be filled in and verified. |

**File contents:** every file is zero bytes. No docstrings, no signatures, no imports.

## 3. Structure

```
src/
├── __init__.py
├── config.py
├── models/          __init__ · base · notebook · source · ingestion_job · chat
├── services/        __init__ · database · storage · queue
├── rag/
│   ├── __init__.py
│   ├── schemas.py
│   ├── ingestion/
│   │   ├── __init__.py
│   │   ├── service.py
│   │   ├── loaders/   __init__ · base · pdf_loader · web_loader · text_loader
│   │   └── chunkers/  __init__ · base · structural · recursive · table · semantic
│   ├── retrieval/     __init__ · pipeline · query_rewriter · hybrid_search
│   │                  reranker · embeddings
│   └── generation/
│       ├── __init__ · service · verifier · summarizer
│       └── prompts/   __init__ · qa_system · qa_citation · summary · hyde
├── workers/         __init__ · ingestion_worker · settings
└── api/
    ├── __init__ · app · dependencies
    └── routes/      __init__ · notebooks · sources · chat · summary · health

eval/
├── __init__.py
├── dataset/         qa_pairs.jsonl
├── metrics/         __init__ · retrieval · faithfulness
├── run_eval.py
└── compare.py

scripts/             ingest_cli · query_cli · seed_eval

tests/
├── conftest.py
├── unit/rag/        .gitkeep
├── unit/api/        .gitkeep
└── integration/     test_ingestion_e2e · test_retrieval_e2e
```

## 4. Decisions Not Covered by `architecture.md`

Three gaps in the source document, resolved here:

1. **`__init__.py` at every package level**, including `src/__init__.py`,
   `eval/__init__.py`, and `eval/metrics/__init__.py` — all omitted from the §3 tree.
   `docker-compose.yml` runs `uvicorn src.api.app:create_app`, which requires `src` to
   be an importable package. Explicit `__init__.py` files are preferred over relying on
   implicit namespace packages.

2. **`.gitkeep` in `tests/unit/rag/` and `tests/unit/api/`.** Git does not track empty
   directories. These two directories contain no named files in §3, so without a
   placeholder they disappear at commit time. Every other directory has at least one
   file.

3. **`api/routes/graph.py` omitted** alongside the other Phase 8 modules, for
   consistency with the exclusion in §2.

## 5. Success Criteria

- The tree matches `architecture.md` §3, minus the documented exclusions.
- Every file is zero bytes.
- `git status` shows all directories tracked — none lost to git's empty-directory rule.

## 6. Consequences

The tree is not importable and not runnable. `pytest`, `uvicorn`, and `arq` will all
fail until Phase 1 adds packaging and content. This is intended: the skeleton records
the agreed structure, and structure is the claim Phase 1 fills in.
