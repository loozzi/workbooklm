# /src/rag/retrieval/pipeline.py


from rag.retrieval.embeddings import EmbeddingService
from rag.retrieval.query_rewriter import QueryRewriterProtocol
from rag.retrieval.reranker import RerankerProtocol
from rag.retrieval.vector_store import VectorStore
from rag.schemas import RetrievalResult


class RetrievalPipeline:
    def __init__(
            self, 
            embedding_service: EmbeddingService,
            vector_store: VectorStore,
            rewriter: QueryRewriterProtocol = None,
            reranker: RerankerProtocol = None
        ):
        self.embedding_service = embedding_service
        self.vector_store = vector_store
        self.rewriter = rewriter
        self.reranker = reranker

    def retrieve(self, query: str) -> RetrievalResult:
        if self.rewriter:
            query = self.rewriter.rewrite(query)
        results = self.embedding_service.embed(query)
        if self.reranker:
            results = self.reranker.rerank(query, results)
        return results

    async def aretrieve(self, query: list[str]) -> RetrievalResult:
        if self.rewriter:
            query = await self.rewriter.arewrite(query)
        results = await self.embedding_service.aembed(query)
        if self.reranker:
            results = await self.reranker.arerank(query, results)
        return results