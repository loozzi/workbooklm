# /tests/unit/services/test_llm_pricing.py
"""Token counts to money (architecture.md §8.3).

Expected values are worked by hand from the per-1M-token rates, not recomputed with
the table: a test that multiplies `PRICING[...]` itself agrees with any typo in it.
"""

from decimal import Decimal

from services.llm.pricing import price


def test_fresh_input_and_output_are_billed_at_their_own_rates() -> None:
    # gpt-4o-mini: 0.15 in, 0.60 out per 1M -> 1M in + 1M out = 0.75
    assert price("gpt-4o-mini", 1_000_000, 1_000_000, 0) == Decimal("0.75")


def test_cached_input_is_carved_out_of_input_and_billed_at_the_cached_rate() -> None:
    # 1M input of which 400k were cache hits: 600k * 0.15 + 400k * 0.075 = 0.09 + 0.03
    assert price("gpt-4o-mini", 1_000_000, 0, 400_000) == Decimal("0.12")


def test_an_unknown_model_is_unpriced_rather_than_free() -> None:
    assert price("no-such-model", 1_000, 1_000, 0) is None


def test_a_local_model_is_priced_at_zero_explicitly() -> None:
    cost = price("llama3.1:8b", 1_000, 1_000, 0)
    assert cost is not None
    assert cost == Decimal("0")
