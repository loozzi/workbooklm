# Suggested questions — design

Date: 2026-09-24 · Decision: D45 (architecture.md)

## Goal

Offer the user questions they can ask with one click:

1. **Follow-ups** after each answer, inside a session.
2. **Starters** on an empty chat (a new session), drawn from the notebook's sources.

Both are decoration. A failed or slow call loses the chips, never the answer or the page.

## Follow-ups

- `rag/generation/suggester.py`: `LLMQuestionSuggester.afollowups(question, answer, passages, count)`,
  prompt in `prompts/suggest.py`. The model replies with JSON `{"questions": [...]}`, and
  `clean_questions` also reads plain lines, removes numbering, duplicates and the question just asked,
  and drops anything over 150 characters. If there are no passages (an abstention), no call is made.
  Failures return `[]`.
- `RagAnswerEngine` puts the text of the chunks generation read on `AnswerRun.passages`, which lives in
  memory only (the snapshot stores ids, D34). It also exposes `suggest_followups`
  (`FollowupSuggesterProtocol`), using the answer's own usage sink.
- `build_producer(suggester=...)` starts the call once the text is saved (inside `persist`), so it runs
  alongside citation verification. The producer waits up to 15 s before `done`, writes the questions to
  `chat_answers.suggested_questions`, and sends
  `suggestions {session_id, answer_id, questions}`. A stopped or empty answer gets no suggestions. If
  Stop arrives after the answer is saved, the pending call is cancelled.
- The ask, retry and edit routes all pass the suggester. It is `None` with the placeholder engine or
  when `suggestions.followup_count = 0`.
- The transcript (`ChatMessageResponse.suggested_questions`) returns them, and the web shows chips
  under the newest answer when nothing newer is pending.

## Starters

- Stored on `notebooks`: `starter_questions` (JSON) and `starter_fingerprint`, the SHA-256 of the
  sorted ids of the notebook's processed sources (`services/suggestions.py`).
- Worker job `refresh_starter_questions(notebook_id)`:
  - If the fingerprint already matches, the job does nothing.
  - Otherwise it samples the first `starter_chunks_per_source` chunks of up to `starter_max_sources`
    sources with `VectorStore.sample_chunks`, a single scroll scoped by notebook and source ids
    (constraint 8), and makes one `suggest_starters` call on the owner's bill.
  - If the call fails or returns nothing, the job writes nothing, so the notebook stays stale.
  - One try, 120 s timeout. With no chat model in the worker, the job does nothing.
- Enqueued after a successful ingest (deferred by `starter_debounce_seconds` so an upload burst causes
  one regeneration) and after a source delete. The arq job id is
  `starters:<notebook>:<fingerprint>`, so repeated enqueues of the same state are dropped.
- `GET /notebooks/{id}/starter-questions` → `{questions, status}`:
  - `ready`: the fingerprint matches, or the notebook has no processed sources (in which case
    `questions` is `[]`).
  - `pending`: the stored set is stale. The response returns the old set and enqueues a refresh.
  - `off`: `starter_count = 0`.

  The GET never generates questions itself; it only enqueues. This is the safety net for notebooks
  created before the feature and for lost enqueues.
- Web: `EmptyState` fetches starters, polls every 4 s (up to 15 times) while `pending`, and falls back
  to two generic chips when there are none.

## Config

`WORKBOOKLM_SUGGESTIONS__{FOLLOWUP_COUNT=3, STARTER_COUNT=5, STARTER_CHUNKS_PER_SOURCE=3,
STARTER_MAX_SOURCES=12, STARTER_DEBOUNCE_SECONDS=15}`. A count of 0 turns that half off.

## Tests

- `tests/unit/rag/test_question_suggester.py`: parsing and degrading.
- `tests/unit/services/test_answer_producer.py`: event order, persistence, ledger, a failing
  suggester, a stopped answer.
- `tests/unit/workers/test_suggestion_worker.py`: regenerate / no-op / stale-on-failure / empty
  notebook / no model.
- `tests/unit/workers/test_ingestion_worker.py`: an ingest enqueues a deferred refresh; a failed one
  does not.
- `tests/unit/api/test_starter_questions.py`: ready / pending + job id / no sources / ownership.
- `tests/unit/api/test_source_cascade.py`: a delete enqueues a refresh.

## Out of scope

Measuring suggestion quality in eval, and showing live chips from the `suggestions` event before
`done` (see docs/TODOS.md).
