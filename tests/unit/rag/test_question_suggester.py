# /tests/unit/rag/test_question_suggester.py
"""Suggested questions degrade like the title: whatever the model does, the caller
gets a clean list — possibly empty — and never an exception."""

import pytest
from langchain_core.messages import AIMessage

from rag.generation.suggester import MAX_QUESTION_CHARS, LLMQuestionSuggester, clean_questions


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
        (
            '{"questions": ["What is RRF?", "How is k chosen?"]}',
            ["What is RRF?", "How is k chosen?"],
        ),
        (
            '```json\n{"questions": ["Một?", "Hai?"]}\n```',
            ["Một?", "Hai?"],
        ),
        ("Here you go:\n1. What is RRF?\n2) How is k chosen?", [
            "Here you go:", "What is RRF?", "How is k chosen?"
        ]),
        ("- \"Quoted?\"\n* Bulleted?", ["Quoted?", "Bulleted?"]),
        ("", []),
    ],
)
def test_a_reply_is_read_as_json_or_as_lines(raw: str, expected: list[str]) -> None:
    assert clean_questions(raw, limit=5) == expected


def test_duplicates_the_asked_question_and_overlong_lines_are_dropped() -> None:
    raw = (
        '{"questions": ["What is RRF?", "what is  rrf?", "Why?", "'
        + "x" * (MAX_QUESTION_CHARS + 1)
        + '", "How?"]}'
    )

    assert clean_questions(raw, limit=5, exclude=["WHY?"]) == ["What is RRF?", "How?"]


def test_the_list_is_cut_to_the_limit() -> None:
    assert clean_questions('{"questions": ["a?", "b?", "c?"]}', limit=2) == ["a?", "b?"]


async def test_followups_are_asked_under_their_own_operation_with_the_passages() -> None:
    llm = FakeLLM('{"questions": ["Next?"]}')

    questions = await LLMQuestionSuggester(llm).afollowups(
        "What is RRF?", "A fusion method.", ["RRF fuses rankings."], count=3
    )

    assert questions == ["Next?"]
    [(operation, messages)] = llm.calls
    assert operation == "suggest_followups"
    assert "RRF fuses rankings." in messages[1].content


async def test_no_passages_means_no_call() -> None:
    llm = FakeLLM('{"questions": ["Next?"]}')
    suggester = LLMQuestionSuggester(llm)

    assert await suggester.afollowups("q", "a", []) == []
    assert await suggester.astarters([]) == []
    assert llm.calls == []


async def test_a_failed_call_is_an_empty_list() -> None:
    llm = FakeLLM(error=RuntimeError("provider down"))

    assert await LLMQuestionSuggester(llm).astarters(["text"], count=5) == []


async def test_starters_are_asked_under_their_own_operation() -> None:
    llm = FakeLLM('{"questions": ["A?", "B?"]}')

    assert await LLMQuestionSuggester(llm).astarters(["one", "two"], count=5) == ["A?", "B?"]
    assert llm.calls[0][0] == "suggest_starters"
