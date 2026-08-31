# /src/rag/retrieval/query_rewriter.py

from typing import Protocol


class QueryRewriterProtocol(Protocol):
    def rewrite(self, query: str) -> list[str]:
        raise NotImplementedError("Subclasses must implement the rewrite method.")

    async def arewrite(self, query: str) -> list[str]:
        raise NotImplementedError("Subclasses must implement the arewrite method.")