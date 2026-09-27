# /src/rag/retrieval/query_condenser.py

from functools import lru_cache
from typing import Protocol

import structlog
import tiktoken
from langchain_core.messages import HumanMessage, SystemMessage

from rag.generation.prompts.condense import CONDENSE_SYSTEM_PROMPT
from rag.schemas import ChatTurn
from services.llm.client import LLMClient

log = structlog.get_logger(__name__)

_TOKENIZER = "cl100k_base"


@lru_cache(maxsize=1)
def _encoding() -> tiktoken.Encoding:
    """Built once per process: `get_encoding` reads the BPE ranks from disk."""
    return tiktoken.get_encoding(_TOKENIZER)


class QueryCondenserProtocol(Protocol):
    async def acondense(
        self, query: str, history: list[ChatTurn], max_history_tokens: int
    ) -> str: ...


def trim_history(history: list[ChatTurn], max_tokens: int) -> list[ChatTurn]:
    """The most recent unbroken run of turns that fits `max_tokens`, oldest first."""
    encoding = _encoding()
    kept: list[ChatTurn] = []
    remaining = max_tokens
    for turn in reversed(history):
        if remaining <= 0:
            break
        tokens = encoding.encode(turn.content)
        if len(tokens) <= remaining:
            kept.append(turn)
            remaining -= len(tokens)
            continue
        if not kept:
            kept.append(turn.model_copy(update={"content": encoding.decode(tokens[:remaining])}))
        break
    kept.reverse()
    return kept


class LLMQueryCondenser:
    """Takes an `LLMClient` rather than building one (D27), like `LLMQueryRewriter`."""

    def __init__(self, llm: LLMClient) -> None:
        self._llm = llm

    async def acondense(
        self, query: str, history: list[ChatTurn], max_history_tokens: int
    ) -> str:
        """The standalone question — or `query` itself when condensing cannot help."""
        trimmed = trim_history(history, max_history_tokens)
        if not trimmed:
            return query

        transcript = "\n".join(f"{turn.role.capitalize()}: {turn.content}" for turn in trimmed)
        messages = [
            SystemMessage(CONDENSE_SYSTEM_PROMPT),
            HumanMessage(f"Conversation:\n{transcript}\n\nFollow-up question: {query}"),
        ]
        try:
            response = await self._llm.ainvoke("condense_query", messages)
        except Exception as exc:
            log.warning("query_condense.failed", error_type=type(exc).__name__)
            return query

        return response.text.strip() or query
