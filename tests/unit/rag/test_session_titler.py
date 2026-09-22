# /tests/unit/rag/test_session_titler.py
"""Naming a chat from its first question.

The titler degrades, never fails: whatever the model does — decorates, rambles,
returns nothing, raises — the session still gets a readable one-line title.
"""

import pytest
from langchain_core.messages import AIMessage

from rag.generation.titler import (
    FALLBACK_TITLE_CHARS,
    MAX_TITLE_CHARS,
    LLMSessionTitler,
    clean_title,
    fallback_title,
)


class FakeLLM:
    def __init__(self, content: str = "", error: Exception | None = None) -> None:
        self._content = content
        self._error = error
        self.calls: list[tuple[str, list]] = []

    async def ainvoke(self, operation, messages, **_):
        self.calls.append((operation, list(messages)))
        if self._error:
            raise self._error
        return AIMessage(self._content)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Vector databases in RAG", "Vector databases in RAG"),
        ('"Vector databases in RAG."', "Vector databases in RAG"),
        ("Title: MCP server basics", "MCP server basics"),
        ("Tiêu đề: Cơ sở dữ liệu vector", "Cơ sở dữ liệu vector"),
        ("## **HNSW indexing**", "HNSW indexing"),
        ("\n\nHNSW indexing\nThis title covers HNSW.", "HNSW indexing"),
        ("   ", None),
        ('""', None),
    ],
)
def test_a_model_reply_is_cleaned_into_one_line(raw: str, expected: str | None) -> None:
    assert clean_title(raw) == expected


def test_an_overlong_reply_is_cut_at_a_word() -> None:
    title = clean_title("word " * 40)

    assert title is not None
    assert len(title) <= MAX_TITLE_CHARS + 1
    assert title.endswith("word…")


def test_a_short_question_is_its_own_fallback() -> None:
    assert fallback_title("  What is\nHNSW?  ") == "What is HNSW?"


def test_a_long_question_falls_back_cut_at_a_word() -> None:
    title = fallback_title("Explain " + "the vector database indexing " * 10)

    assert len(title) <= FALLBACK_TITLE_CHARS + 1
    assert title.endswith("…")
    assert " …" not in title


@pytest.mark.asyncio
async def test_the_title_comes_from_one_title_call() -> None:
    llm = FakeLLM("Vector databases")

    title = await LLMSessionTitler(llm).atitle("Vector database là gì?")  # type: ignore[arg-type]

    assert title == "Vector databases"
    assert [operation for operation, _ in llm.calls] == ["title"]
    assert llm.calls[0][1][-1].content == "Vector database là gì?"


@pytest.mark.asyncio
async def test_a_failed_call_falls_back_to_the_question() -> None:
    llm = FakeLLM(error=RuntimeError("provider down"))

    assert await LLMSessionTitler(llm).atitle("What is HNSW?") == "What is HNSW?"  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_a_blank_reply_falls_back_to_the_question() -> None:
    assert await LLMSessionTitler(FakeLLM("  ")).atitle("What is HNSW?") == "What is HNSW?"  # type: ignore[arg-type]
