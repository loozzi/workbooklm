# /tests/unit/rag/test_query_condenser.py
"""Turning a follow-up into a question that stands on its own (architecture.md §5.2).

Two contracts: which slice of history fits the token budget — a pure function, tested
with text whose cl100k token count is known by construction — and what the condenser
sends to and reads back from the LLM, faked at `LLMClient`'s boundary.
"""

from langchain_core.messages import AIMessage

from rag.retrieval.query_condenser import LLMQueryCondenser, trim_history
from rag.schemas import ChatTurn


def words(n: int) -> str:
    # "hello" then " hello" repeated: exactly n tokens in cl100k_base.
    return "hello" + " hello" * (n - 1)


def user(content: str) -> ChatTurn:
    return ChatTurn(role="user", content=content)


def assistant(content: str) -> ChatTurn:
    return ChatTurn(role="assistant", content=content)


# ── trimming ──────────────────────────────────────────────────────────────────


def test_the_newest_turns_that_fit_are_kept_in_their_original_order() -> None:
    history = [user(words(5)), assistant(words(5)), user("q" + words(4))]

    assert trim_history(history, max_tokens=10) == history[1:]


def test_trimming_stops_at_the_first_turn_that_does_not_fit() -> None:
    # The oldest turn would fit on its own, but keeping it would leave a hole in the
    # conversation the condenser then reads as if nothing were said in between.
    history = [user(words(1)), assistant(words(20)), user(words(5))]

    assert trim_history(history, max_tokens=10) == [history[2]]


def test_a_newest_turn_larger_than_the_budget_is_cut_to_its_beginning() -> None:
    trimmed = trim_history([assistant(words(20))], max_tokens=10)

    assert trimmed == [assistant(words(10))]


def test_a_zero_budget_keeps_nothing() -> None:
    assert trim_history([user(words(1))], max_tokens=0) == []


# ── condensing ────────────────────────────────────────────────────────────────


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


HISTORY = [
    user("what speeds up Qdrant?"),
    assistant("1. HNSW tuning 2. scalar quantization"),
]


async def test_a_follow_up_is_rewritten_from_the_conversation() -> None:
    llm = FakeLLM("  How does scalar quantization speed up Qdrant?\n")

    standalone = await LLMQueryCondenser(llm).acondense(
        "how does the second one work?", HISTORY, max_history_tokens=2000
    )

    assert standalone == "How does scalar quantization speed up Qdrant?"
    [(operation, messages)] = llm.calls
    assert operation == "condense_query"
    text = sent_text(messages)
    assert "how does the second one work?" in text
    assert "what speeds up Qdrant?" in text
    assert "1. HNSW tuning 2. scalar quantization" in text


async def test_only_history_within_the_budget_reaches_the_prompt() -> None:
    llm = FakeLLM("standalone")
    history = [user(words(50)), assistant("scalar quantization")]

    await LLMQueryCondenser(llm).acondense("and that?", history, max_history_tokens=10)

    [(_, messages)] = llm.calls
    assert "scalar quantization" in sent_text(messages)
    assert "hello" not in sent_text(messages)


async def test_no_usable_history_means_no_llm_call() -> None:
    llm = FakeLLM("unused")
    condenser = LLMQueryCondenser(llm)

    assert await condenser.acondense("q", [], max_history_tokens=2000) == "q"
    assert await condenser.acondense("q", HISTORY, max_history_tokens=0) == "q"
    assert llm.calls == []


async def test_a_failed_llm_call_falls_back_to_the_question() -> None:
    llm = FakeLLM(error=TimeoutError("provider timed out"))

    assert await LLMQueryCondenser(llm).acondense("q", HISTORY, max_history_tokens=2000) == "q"


async def test_a_blank_reply_falls_back_to_the_question() -> None:
    llm = FakeLLM(" \n ")

    assert await LLMQueryCondenser(llm).acondense("q", HISTORY, max_history_tokens=2000) == "q"
