# /src/services/llm/pricing.py

from dataclasses import dataclass
from decimal import Decimal

PRICING_VERSION = "2026-09-23"

_PER_TOKENS = Decimal(1_000_000)
_QUANTUM = Decimal("0.000001")


@dataclass(frozen=True)
class ModelPrice:
    input: Decimal
    cached_input: Decimal
    output: Decimal


PRICING: dict[str, ModelPrice] = {
    "gpt-4o": ModelPrice(Decimal("2.50"), Decimal("1.25"), Decimal("10.00")),
    "gpt-4o-mini": ModelPrice(Decimal("0.15"), Decimal("0.075"), Decimal("0.60")),
    "claude-sonnet-4-5": ModelPrice(Decimal("3.00"), Decimal("0.30"), Decimal("15.00")),
    "gemini-3.1-flash-live-preview": ModelPrice(
        Decimal("2.00"), Decimal("2.00"), Decimal("0.50")
    ),
    "llama3.1:8b": ModelPrice(Decimal("0"), Decimal("0"), Decimal("0")),
    "qwen3-embedding:0.6b": ModelPrice(Decimal("0"), Decimal("0"), Decimal("0")),
    "text-embedding-3-small": ModelPrice(Decimal("0"), Decimal("0"), Decimal("0")),
    "@cf/baai/bge-m3": ModelPrice(Decimal("0"), Decimal("0"), Decimal("0")),
}


def price(
    model: str, input_tokens: int, output_tokens: int, cached_input_tokens: int
) -> Decimal | None:
    """What one call cost, or None when the model is not in the table."""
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
