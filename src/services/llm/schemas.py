# /src/services/llm/schemas.py

import uuid
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

Operation = Literal[
    "condense_query", "query_rewrite", "hyde", "generate", "summarize", "title",
    "suggest_followups", "suggest_starters",
    "deep_search", "graph_extract", "judge",
    "embed_query", "embed_verify", "embed_documents",
    "agent_step", "agent_subagent",
]


class LLMUsage(BaseModel):
    """One attempted call to a model: counts and money, never text."""

    operation: Operation
    notebook_id: uuid.UUID | None = None
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cost_usd: Decimal | None
    pricing_version: str | None
    latency_ms: int
    status: Literal["ok", "error"]
    error_type: str | None = None
    attempt: int = 1
