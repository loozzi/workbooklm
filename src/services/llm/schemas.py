# /src/services/llm/schemas.py
"""The usage record every LLM call produces (architecture.md §8.3).

Shaped after the `llm_calls` ledger row (§4.1). `notebook_id` is on the record because
the entry point knows it when it builds the client, so every record and log line is
self-describing. The other linkage columns — `user_id`, `message_id`, `job_id` — are
added by the caller when it persists the row, which is still the caller's job.
"""

import uuid
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

# Which step of the pipeline caused the call — the axis a cost question is asked along.
# A closed set rather than `str` so a typo fails at the call site instead of appearing
# as a new, one-row operation in the usage report. Adding a caller (a deep agent, say)
# means adding a value here; the ledger column is a VARCHAR, so no migration follows.
#
# The `embed_*` values are embedding calls, one per step that embeds: the query side
# of retrieval, the citation verifier's claims, and an ingest's chunks. Split three
# ways because they scale with different things — questions, answers, documents —
# and "why did embedding spend go up?" is answered by which of the three moved.
#
# `agent_step` is one model turn of the agent engine (D47); `agent_subagent` is a turn
# inside a subagent it delegated to. Recorded by `UsageCallbackHandler`, not
# `LLMClient`, because the agent holds its chat model itself.
Operation = Literal[
    "condense_query", "query_rewrite", "hyde", "generate", "summarize", "title",
    "suggest_followups", "suggest_starters",
    "deep_search", "graph_extract", "judge",
    "embed_query", "embed_verify", "embed_documents",
    "agent_step", "agent_subagent",
]


class LLMUsage(BaseModel):
    """One attempted call to a model: counts and money, never text.

    Mostly text-generating calls through `LLMClient`; embedding calls arrive through
    `MeteredEmbeddingService` in the same shape, with `output_tokens` always 0.
    """

    operation: Operation
    # None for calls made outside a notebook (eval, CLIs), matching the nullable column.
    notebook_id: uuid.UUID | None = None
    # `str`, not the `LLMSettings.provider` Literal: the ledger must accept a row from a
    # provider that config no longer offers, and eval may run a judge config never names.
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    # No default on either: "unpriced" must be a decision `_emit` made, not a field
    # someone forgot to pass. None means the model is absent from the price table.
    cost_usd: Decimal | None
    pricing_version: str | None
    latency_ms: int
    # A failed call still consumed input tokens and was billed, so it still gets a row.
    status: Literal["ok", "error"]
    error_type: str | None = None
    attempt: int = 1
