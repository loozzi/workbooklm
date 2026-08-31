# /src/rag/retrieval/reranker.py


from typing import Protocol

from src.rag.schemas import ScoredChunk


class RerankerProtocol(Protocol):
    def rerank(self, query: str, chunks: list[ScoredChunk], top_k: int) -> list[ScoredChunk]:
        raise NotImplementedError("Subclasses must implement the rerank method.")

    async def arerank(
        self, 
        query: str, 
        results: list[ScoredChunk], 
        top_k: int
    ) -> list[ScoredChunk]:
        raise NotImplementedError("Subclasses must implement the arerank method.")