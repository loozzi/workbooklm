# /tests/unit/rag/test_query_rewriter.py
"""Turning a question into what gets searched for (architecture.md §5.2, §8.3).

The LLM is faked at `LLMClient`'s boundary — the rewriter's contract is which
operation it names, what it sends, and how it reads the reply back into queries.
Usage recording is `LLMClient`'s job and is tested there.
"""

from langchain_core.messages import AIMessage

from rag.retrieval.query_rewriter import LLMQueryRewriter


class FakeLLM:
    def __init__(self, content: str = "", error: Exception | None = None) -> None:
        self._content = content
        self._error = error
        self.calls: list[tuple[str, list]] = []

    async def ainvoke(self, operation: str, messages: list, **kwargs) -> AIMessage:
        self.calls.append((operation, messages))
        if self._error is not None:
            raise self._error
        return AIMessage(content=self._content)


def sent_text(messages: list) -> str:
    return "\n".join(str(message.content) for message in messages)


async def test_hyde_searches_with_one_hypothetical_document() -> None:
    llm = FakeLLM("Photosynthesis converts light into chemical energy.")

    rewrites = await LLMQueryRewriter(llm).arewrite("what is photosynthesis?", "hyde")

    assert rewrites == ["Photosynthesis converts light into chemical energy."]
    [(operation, messages)] = llm.calls
    assert operation == "hyde"
    assert "what is photosynthesis?" in sent_text(messages)


async def test_multi_query_reads_one_query_per_line_and_stops_at_the_count() -> None:
    llm = FakeLLM("1. alpha\n2) beta\n\n- gamma\n* delta")

    rewriter = LLMQueryRewriter(llm, multi_query_count=3)

    rewrites = await rewriter.arewrite("how do tides work?", "multi-query")

    assert rewrites == ["alpha", "beta", "gamma"]
    [(operation, messages)] = llm.calls
    assert operation == "query_rewrite"
    assert "how do tides work?" in sent_text(messages)
    assert "3 different search queries" in sent_text(messages)


async def test_none_searches_the_question_itself_without_calling_the_llm() -> None:
    llm = FakeLLM("unused")

    assert await LLMQueryRewriter(llm).arewrite("q", "none") == ["q"]
    assert llm.calls == []


async def test_a_failed_llm_call_falls_back_to_the_question() -> None:
    llm = FakeLLM(error=TimeoutError("provider timed out"))

    assert await LLMQueryRewriter(llm).arewrite("q", "hyde") == ["q"]


async def test_a_blank_reply_falls_back_to_the_question() -> None:
    assert await LLMQueryRewriter(FakeLLM("   \n ")).arewrite("q", "hyde") == ["q"]
    assert await LLMQueryRewriter(FakeLLM("\n\n")).arewrite("q", "multi-query") == ["q"]
