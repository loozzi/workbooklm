# /src/rag/retrieval/query_rewriter.py

from typing import Literal, Protocol


class QueryRewriterProtocol(Protocol):
    def rewrite(self, query: str, type: Literal["hyde", "multi-query", "none"]) -> list[str]:
        raise NotImplementedError("Subclasses must implement the rewrite method.")

    async def arewrite(self, query: str, type: Literal["hyde", "multi-query", "none"]) -> list[str]:
        raise NotImplementedError("Subclasses must implement the arewrite method.") 