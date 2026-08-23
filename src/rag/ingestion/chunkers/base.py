# /src/rag/ingestion/chunkers/base.py


from collections.abc import AsyncIterator
from typing import Protocol

from rag.schemas import ChunkConfig, LoadedDocument


class ChunkerProtocol(Protocol):
    """A chunker is a callable that takes a document and returns an async iterator of chunks."""

    async def chunk(self, document: LoadedDocument, config: ChunkConfig) -> "AsyncIterator[dict]":
        """Chunk a document and return an async iterator of chunks.

        Args:
            document (LoadedDocument): The document to chunk.
            config (ChunkConfig): The configuration for the chunking process.

        Returns:
            AsyncIterator[dict]: An async iterator of chunks.
        """
        ... 