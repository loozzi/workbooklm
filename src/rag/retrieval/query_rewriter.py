# /src/rag/retrieval/query_rewriter.py
"""Turning the user's question into what gets searched for (architecture.md §5.2).

The protocol is what `RetrievalPipeline` depends on; `LLMQueryRewriter` is the one
implementation. It takes an `LLMClient` through its constructor rather than building
one (D27), so usage lands in whichever sink the entry point attached and a test can
pass any object with an `ainvoke` method.
"""

import re
from typing import Literal, Protocol

import structlog
from langchain_core.messages import HumanMessage, SystemMessage

from rag.generation.prompts.hyde import HYDE_SYSTEM_PROMPT
from rag.generation.prompts.multi_query import MULTI_QUERY_SYSTEM_PROMPT
from services.llm.client import LLMClient

log = structlog.get_logger(__name__)

RewriteStrategy = Literal["hyde", "multi-query", "none"]

# "1. ", "2) ", "- ", "* ", "• " — the markers a model adds despite being told not to.
_LIST_MARKER = re.compile(r"^\s*(?:\d+[.)]|[-*•])\s*")


class QueryRewriterProtocol(Protocol):
    # Async only, like the pipeline that calls it (see `pipeline.py`): a sync twin
    # would need a second LLM path and double the code whose numbers eval reports.
    async def arewrite(self, query: str, strategy: RewriteStrategy) -> list[str]: ...


class LLMQueryRewriter:
    def __init__(self, llm: LLMClient, multi_query_count: int = 3) -> None:
        self._llm = llm
        self._multi_query_count = multi_query_count

    async def arewrite(self, query: str, strategy: RewriteStrategy) -> list[str]:
        """The queries to search with — never empty.

        A failed or blank rewrite degrades to the question itself instead of raising:
        rewriting is a recall improvement, and losing it should cost the user some
        recall, not their answer. The failed call is still in the ledger, because
        `LLMClient` recorded it before the exception reached here.
        """
        if strategy == "none":
            return [query]

        try:
            if strategy == "hyde":
                rewrites = await self._hyde(query)
            else:
                rewrites = await self._multi_query(query)
        except Exception as exc:
            log.warning("query_rewrite.failed", strategy=strategy, error_type=type(exc).__name__)
            return [query]

        return rewrites or [query]

    async def _hyde(self, query: str) -> list[str]:
        response = await self._llm.ainvoke(
            "hyde", [SystemMessage(HYDE_SYSTEM_PROMPT), HumanMessage(query)]
        )
        passage = response.text.strip()
        return [passage] if passage else []

    async def _multi_query(self, query: str) -> list[str]:
        prompt = MULTI_QUERY_SYSTEM_PROMPT.format(count=self._multi_query_count)
        response = await self._llm.ainvoke(
            "query_rewrite", [SystemMessage(prompt), HumanMessage(query)]
        )
        lines = (_LIST_MARKER.sub("", line).strip() for line in response.text.splitlines())
        return [line for line in lines if line][: self._multi_query_count]
