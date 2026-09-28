# /src/services/components.py

from config import Settings
from rag.retrieval.embeddings import EmbeddingService, embedding_fingerprint
from rag.retrieval.sparse_encoder import SparseEncoder
from rag.retrieval.vector_store import VectorStore


def build_vector_store(settings: Settings) -> VectorStore:
    """Qdrant, tagged with the live embedding so each model gets its own collections."""
    embedding = settings.embedding
    return VectorStore(
        url=settings.qdrant.url,
        api_key=settings.qdrant.api_key,
        collection_prefix=settings.qdrant.collection_prefix,
        embedding_tag=embedding_fingerprint(
            embedding.provider, embedding.model, embedding.dimensions
        ),
    )


def build_embedding_service(settings: Settings) -> EmbeddingService:
    embedding = settings.embedding
    return EmbeddingService(
        provider=embedding.provider,
        model=embedding.model,
        base_url=embedding.base_url,
        api_key=embedding.api_key,
        account_id=embedding.account_id,
        dimensions=embedding.dimensions,
    )


def build_sparse_encoder(settings: Settings) -> SparseEncoder | None:
    sparse = settings.sparse_embedding
    if not sparse.enabled:
        return None
    return SparseEncoder(
        model=sparse.model,
        language=sparse.language,
        disable_stemmer=sparse.disable_stemmer,
        cache_dir=sparse.cache_dir,
    )
