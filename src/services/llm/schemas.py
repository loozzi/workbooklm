# /src/services/llm/schemas.py

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel


class LLMUsage(BaseModel):
    """Tracks the usage of an LLM request, including tokens and cost."""

    operation: Literal[
        "query_rewrite", "hyde", "generate", "summarize",
        "deep_search", "graph_extract", "rerank", "other"
    ]
    provider: Literal["openai", "ollama", "gemini"]
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cost_usd: Decimal | None = None
    pricing_version: str | None = None
    latency_ms: int | None = None
    status: Literal["success", "error", "timeout"]
    error_type: str | None = None
    attempt: int = 1
