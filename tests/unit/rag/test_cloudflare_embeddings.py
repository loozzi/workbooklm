# /tests/unit/rag/test_cloudflare_embeddings.py
"""The Workers AI client against `httpx.MockTransport` — no network, no account.

What is pinned: the request shape Cloudflare's schema demands, batching under its
100-text cap with vectors kept in input order, retry on 429 but not on a 4xx that
retrying cannot fix, and a loud error on a reply with the wrong vector count.
"""

import json

import httpx
import pytest

from rag.retrieval.cloudflare_embeddings import (
    CloudflareEmbeddingError,
    CloudflareWorkersAIEmbeddings,
)


def ok(texts: list[str]) -> httpx.Response:
    """One 2-d vector per text, encoding the text's length so order is checkable."""
    return httpx.Response(
        200,
        json={
            "success": True,
            "errors": [],
            "result": {"shape": [len(texts), 2], "data": [[float(len(t)), 0.0] for t in texts]},
        },
    )


def make(handler, **kwargs) -> CloudflareWorkersAIEmbeddings:
    return CloudflareWorkersAIEmbeddings(
        account_id="acc",
        api_token="tok",
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


async def test_request_shape_and_batching_keep_input_order() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return ok(json.loads(request.content)["text"])

    texts = ["a" * n for n in range(1, 6)]
    vectors = await make(handler, batch_size=2).aembed_documents(texts)

    assert [v[0] for v in vectors] == [1.0, 2.0, 3.0, 4.0, 5.0]
    assert [len(json.loads(r.content)["text"]) for r in seen] == [2, 2, 1]
    first = seen[0]
    assert first.url.path == "/client/v4/accounts/acc/ai/run/@cf/baai/bge-m3"
    assert first.headers["authorization"] == "Bearer tok"
    assert json.loads(first.content)["truncate_inputs"] is True


def test_sync_path_matches_async() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return ok(json.loads(request.content)["text"])

    assert make(handler).embed_query("abc") == [3.0, 0.0]


async def test_rate_limit_is_retried() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"retry-after": "0"}, json={"success": False})
        return ok(json.loads(request.content)["text"])

    assert await make(handler).aembed_query("xy") == [2.0, 0.0]
    assert calls == 2


async def test_bad_credentials_fail_without_retrying() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            401, json={"success": False, "errors": [{"message": "Authentication error"}]}
        )

    with pytest.raises(CloudflareEmbeddingError, match="Authentication error"):
        await make(handler).aembed_query("x")
    assert calls == 1


async def test_wrong_vector_count_is_an_error_not_a_misalignment() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return ok(["only one"])

    with pytest.raises(CloudflareEmbeddingError, match="1 vectors for 2"):
        await make(handler).aembed_documents(["a", "b"])


def test_batch_size_above_the_schema_cap_is_refused() -> None:
    with pytest.raises(ValueError, match="batch_size"):
        make(lambda r: ok([]), batch_size=101)
