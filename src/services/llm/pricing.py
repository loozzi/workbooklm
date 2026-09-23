# /src/services/llm/pricing.py
"""USD per 1M tokens, as code rather than configuration (architecture.md §8.3).

Prices in `.env` would drift silently between environments and could not be tested;
here they are reviewed, diffed, and stamped onto every row by `PRICING_VERSION`, so a
price change never rewrites what past rows cost. Bump the version with any edit.
"""

from dataclasses import dataclass
from decimal import Decimal

PRICING_VERSION = "2026-09-23"

_PER_TOKENS = Decimal(1_000_000)
# The ledger column is NUMERIC(12,6); rounding here keeps the value in memory, in the
# log line and in the row identical.
_QUANTUM = Decimal("0.000001")


@dataclass(frozen=True)
class ModelPrice:
    input: Decimal
    cached_input: Decimal
    output: Decimal


# Decimal from strings, never floats: `Decimal(0.15)` is 0.1499999999999999944...
PRICING: dict[str, ModelPrice] = {
    "gpt-4o": ModelPrice(Decimal("2.50"), Decimal("1.25"), Decimal("10.00")),
    "gpt-4o-mini": ModelPrice(Decimal("0.15"), Decimal("0.075"), Decimal("0.60")),
    "claude-sonnet-4-5": ModelPrice(Decimal("3.00"), Decimal("0.30"), Decimal("15.00")),
    # Provisional, supplied by the operator rather than read off a price sheet: the
    # model is reached through an OpenAI-compatible gateway, so the rate here is the
    # gateway's, not the upstream provider's. Cached input is priced as fresh input
    # because no cached rate was given — the conservative direction, since a made-up
    # discount under-reports spend and reads as if it had been verified. Replace both
    # this rate and the row's provisional status once the gateway publishes its terms.
    "gemini-3.1-flash-live-preview": ModelPrice(
        Decimal("2.00"), Decimal("2.00"), Decimal("0.50")
    ),
    # Local: zero is a fact about the model, and a different fact from "unknown".
    "llama3.1:8b": ModelPrice(Decimal("0"), Decimal("0"), Decimal("0")),
    # ── embeddings ── input only; `output` is never charged because an embedding
    # call reports no output tokens. Keyed by model name like the chat rows, so the
    # same name under two providers shares a row — true of none of these today.
    #
    # Provisional zeros, set by the operator for the default model of each provider
    # (`config.DEFAULT_EMBEDDING_MODELS`) so the ledger records embedding calls now
    # and the rates can follow. Only the Ollama row is a fact; the OpenAI and
    # Workers AI rows are placeholders that under-report until real rates replace
    # them — bump PRICING_VERSION when they do.
    "qwen3-embedding:0.6b": ModelPrice(Decimal("0"), Decimal("0"), Decimal("0")),
    "text-embedding-3-small": ModelPrice(Decimal("0"), Decimal("0"), Decimal("0")),
    "@cf/baai/bge-m3": ModelPrice(Decimal("0"), Decimal("0"), Decimal("0")),
}


def price(
    model: str, input_tokens: int, output_tokens: int, cached_input_tokens: int
) -> Decimal | None:
    """What one call cost, or None when the model is not in the table.

    None rather than zero: an unpriced call surfaces as `unpriced_calls` in the usage
    report instead of hiding behind a confidently wrong total.

    `cached_input_tokens` is a subset of `input_tokens`, not an addition to it —
    LangChain's `usage_metadata` counts cache hits inside `input_tokens` for every
    provider — so it is carved out before the fresh-input rate is applied.
    """
    rates = PRICING.get(model)
    if rates is None:
        return None
    fresh_input = max(input_tokens - cached_input_tokens, 0)
    total = (
        fresh_input * rates.input
        + cached_input_tokens * rates.cached_input
        + output_tokens * rates.output
    )
    return (total / _PER_TOKENS).quantize(_QUANTUM)
