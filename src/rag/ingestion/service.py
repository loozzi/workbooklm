# /src/rag/ingestion/service.py

from zipfile import Path

from rag.retrieval.vector_store import VectorStore
from rag.schemas import ChunkConfig, SourceMetadata


class IngestionService:
    """The ingestion service is responsible for ingesting documents into the system.

    It handles the entire ingestion process, including loading, chunking, and storing
    the document and its metadata.
    """

    def __init__(
        self, 
        embedding_service: any,
        vector_store: VectorStore,    
    ):...

    async def ingest(self,
        file_path: Path,
        source_metadata: SourceMetadata,
        chunk_config: ChunkConfig
    ):
        """Full ingestion pipeline: load → chunk → embed → upsert.

        This method is framework-agnostic. It receives a file path and metadata,
        returns an IngestionResult. The caller (worker or CLI) handles DB updates
        and file retrieval from object storage.

        Returns:
            IngestionResult with chunk_count, duration_ms, and any warnings.

        Raises:
            LoaderError: If the file cannot be parsed.
            EmbeddingError: If embedding generation fails.
            VectorStoreError: If Qdrant upsert fails.
        """
        ...
