# /tests/unit/services/test_metered_embeddings.py
"""Every embedding call, successful or not, becomes one LLMUsage.

The embedder is faked at its own boundary (`aembed`/`abatch_embed`) and the token
counter is injected, so counts are exact without a tokenizer vocabulary. Pricing, the
sink and the wrapper stay real, because what is under test is the record they produce.
"""

import asyncio
import uuid
from decimal import Decimal

import pytest
from structlog.testing import capture_logs

from services.llm.embeddings import MeteredEmbeddingService, estimate_tokens
from services.llm.pricing import PRICING_VERSION
from services.llm.schemas import LLMUsage
from services.llm.usage import ListUsageSink

NOTEBOOK_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")


class ProviderDown(Exception):
    """Stands in for an embedder's exception; only its class name reaches the ledger."""


class FakeEmbeddingService:
    def __init__(self, error: BaseException | None = None) -> None:
        self._error = error
        self.calls: list[tuple[str, object]] = []

    async def aembed(self, text: str, dimension: int) -> list[float]:
        self.calls.append(("aembed", text))
        if self._error is not None:
            raise self._error
        return [0.0] * dimension

    async def abatch_embed(self, texts: list[str], dimension: int) -> list[list[float]]:
        self.calls.append(("abatch_embed", texts))
        if self._error is not None:
            raise self._error
        return [[0.0] * dimension for _ in texts]

    def embed(self, text: str, dimension: int) -> list[float]:
        return [1.0] * dimension


class ExplodingSink:
    def record(self, usage: LLMUsage) -> None:
        raise RuntimeError("ledger is down")


def metered(inner, sink=None, model_name: str = "@cf/baai/bge-m3") -> MeteredEmbeddingService:
    return MeteredEmbeddingService(
        inner,
        operation="embed_documents",
        provider="cloudflare",
        model_name=model_name,
        sink=sink,
        notebook_id=NOTEBOOK_ID,
        count_tokens=len,  # one token per character: exact and easy to work by hand
    )


async def test_a_batch_is_one_record_counting_every_text() -> None:
    sink = ListUsageSink()
    service = metered(FakeEmbeddingService(), sink)

    vectors = await service.abatch_embed(["abc", "de"], 4)

    assert len(vectors) == 2
    [usage] = sink.records
    assert usage.operation == "embed_documents"
    assert usage.provider == "cloudflare"
    assert usage.model == "@cf/baai/bge-m3"
    assert usage.notebook_id == NOTEBOOK_ID
    assert usage.input_tokens == 5
    assert usage.output_tokens == 0
    assert usage.status == "ok"


async def test_a_single_embedding_is_one_record() -> None:
    sink = ListUsageSink()
    service = metered(FakeEmbeddingService(), sink)

    await service.aembed("hello", 4)

    [usage] = sink.records
    assert usage.input_tokens == 5


async def test_a_priced_model_is_stamped_with_cost_and_version() -> None:
    sink = ListUsageSink()
    await metered(FakeEmbeddingService(), sink).aembed("hello", 4)

    [usage] = sink.records
    assert usage.cost_usd == Decimal("0")
    assert usage.pricing_version == PRICING_VERSION


async def test_an_unpriced_model_records_none_rather_than_zero() -> None:
    sink = ListUsageSink()
    await metered(FakeEmbeddingService(), sink, model_name="no-such-embedder").aembed("hi", 4)

    [usage] = sink.records
    assert usage.cost_usd is None
    assert usage.pricing_version is None


async def test_a_failed_call_is_recorded_and_the_error_propagates() -> None:
    sink = ListUsageSink()
    service = metered(FakeEmbeddingService(error=ProviderDown("503")), sink)

    with pytest.raises(ProviderDown):
        await service.abatch_embed(["abc"], 4)

    [usage] = sink.records
    assert usage.status == "error"
    assert usage.error_type == "ProviderDown"
    assert usage.input_tokens == 3


async def test_a_cancelled_call_is_still_recorded() -> None:
    sink = ListUsageSink()
    service = metered(FakeEmbeddingService(error=asyncio.CancelledError()), sink)

    with pytest.raises(asyncio.CancelledError):
        await service.aembed("abc", 4)

    [usage] = sink.records
    assert usage.error_type == "CancelledError"


async def test_a_broken_sink_never_fails_the_embedding() -> None:
    with capture_logs() as logs:
        vector = await metered(FakeEmbeddingService(), ExplodingSink()).aembed("abc", 4)

    assert vector == [0.0] * 4
    assert any(entry["event"] == "llm.usage_record_failed" for entry in logs)


async def test_without_a_sink_the_call_is_still_logged() -> None:
    with capture_logs() as logs:
        await metered(FakeEmbeddingService()).aembed("abc", 4)

    [entry] = [e for e in logs if e["event"] == "llm.call"]
    assert entry["operation"] == "embed_documents"
    assert entry["input_tokens"] == 3
    assert entry["text_count"] == 1


def test_sync_methods_pass_through_unmetered() -> None:
    sink = ListUsageSink()
    assert metered(FakeEmbeddingService(), sink).embed("abc", 2) == [1.0, 1.0]
    assert sink.records == []


def test_the_default_counter_counts_tokens_not_characters() -> None:
    text = "the quick brown fox jumps over the lazy dog"
    assert 0 < estimate_tokens(text) < len(text)
    assert estimate_tokens("") == 0
