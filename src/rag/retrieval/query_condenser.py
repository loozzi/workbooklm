# /src/rag/retrieval/query_condenser.py
"""A follow-up question made self-contained before anything retrieves with it (§5.2).

A stage of its own rather than a mode of the rewriter (D28): `rewrite_strategy="none"`
must stay "no LLM call", the reranker needs the standalone question while a HyDE
rewrite is a passage, and eval has to attribute recall and latency to condensing and
to rewriting separately.
"""

from functools import lru_cache
from typing import Protocol

import structlog
import tiktoken
from langchain_core.messages import HumanMessage, SystemMessage

from rag.generation.prompts.condense import CONDENSE_SYSTEM_PROMPT
from rag.schemas import ChatTurn
from services.llm.client import LLMClient

log = structlog.get_logger(__name__)

# One tokenizer for every provider. The budget guards cost and context size — money is
# taken from the provider's own `usage_metadata` — so a 10-20% disagreement with
# Gemini's or Llama's tokenizer is absorbed by a conservative budget, and asking the
# model to count would crash every non-OpenAI model (LangChain falls back to a GPT-2
# tokenizer from `transformers`, which is not installed).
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
    """The most recent unbroken run of turns that fits `max_tokens`, oldest first.

    Walks back from the newest turn and stops at the first one that does not fit,
    rather than skipping it to reach an older one that would: a transcript with a hole
    in it reads as if nothing was said in between, which is worse context than less
    context. A newest turn bigger than the whole budget is cut to its beginning instead
    of dropped — the turn a follow-up refers to is almost always the last one, and an
    enumerated answer puts its items at the top.
    """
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
        """The standalone question — or `query` itself when condensing cannot help.

        Falls back to the question on a failed or blank call, for the same reason the
        rewriter does: condensing improves recall on follow-ups, and losing it should
        cost some recall, not the answer. `LLMClient` has already recorded the call.
        """
        trimmed = trim_history(history, max_history_tokens)
        if not trimmed:
            return query

        # The conversation goes in as one transcript, not as alternating chat messages:
        # handed a real conversation, a model continues it and answers the question.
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
