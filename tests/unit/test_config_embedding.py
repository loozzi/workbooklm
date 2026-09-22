# /tests/unit/test_config_embedding.py
"""The embedding configuration group: one-line provider switching, and its refusals.

`EmbeddingSettings(...)` directly rather than through `Settings`, so a developer's
src/.env cannot decide whether these pass.
"""

import pytest
from pydantic import ValidationError

from config import EmbeddingSettings
from rag.retrieval.embeddings import embedding_fingerprint


def test_provider_alone_resolves_model_and_dimensions() -> None:
    embedding = EmbeddingSettings(
        provider="cloudflare", cloudflare={"account_id": "acc", "api_token": "tok"}
    )
    assert embedding.model == "@cf/baai/bge-m3"
    assert embedding.dimensions == 1024
    assert embedding.api_key == "tok"
    assert embedding.account_id == "acc"


def test_inactive_providers_keep_their_credentials_unused() -> None:
    """Every provider can be configured at once; only the active one is mapped."""
    embedding = EmbeddingSettings(
        provider="ollama",
        openai={"api_key": "sk-x"},
        cloudflare={"account_id": "acc", "api_token": "tok"},
    )
    assert embedding.base_url == "http://localhost:11434"
    assert embedding.api_key is None
    assert embedding.account_id is None


def test_explicit_dimensions_win_over_the_table() -> None:
    embedding = EmbeddingSettings(
        provider="openai", model="text-embedding-3-large", dimensions=1024
    )
    assert embedding.dimensions == 1024


def test_unknown_model_without_dimensions_refuses_to_boot() -> None:
    with pytest.raises(ValidationError, match="DIMENSIONS"):
        EmbeddingSettings(provider="ollama", model="some-new-embedder")


def test_unknown_model_with_dimensions_is_fine() -> None:
    embedding = EmbeddingSettings(provider="ollama", model="some-new-embedder", dimensions=512)
    assert embedding.dimensions == 512


def test_cloudflare_without_credentials_refuses_to_boot() -> None:
    with pytest.raises(ValidationError, match="CLOUDFLARE__API_TOKEN"):
        EmbeddingSettings(provider="cloudflare")


def test_the_old_flat_keys_are_an_error_not_silently_ignored() -> None:
    with pytest.raises(ValidationError, match="api_key"):
        EmbeddingSettings(provider="ollama", api_key="x")


def test_fingerprint_separates_models_of_the_same_width() -> None:
    """The case the fingerprint exists for: both are 1024-d, both must not share."""
    qwen = embedding_fingerprint("ollama", "qwen3-embedding:0.6b", 1024)
    bge = embedding_fingerprint("cloudflare", "@cf/baai/bge-m3", 1024)
    assert qwen != bge
    assert qwen == embedding_fingerprint("ollama", "qwen3-embedding:0.6b", 1024)
    assert all(c.isalnum() or c == "_" for c in bge)
