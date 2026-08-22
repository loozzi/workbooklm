# /src/rag/ingestion/chunkers/base.py


from collections.abc import AsyncIterator
from typing import Protocol

from src.rag.schemas import LoadedDocument


class ChunkerProtocol(Protocol):
    """A chunker is a callable that takes a document and returns an async iterator of chunks."""

    def chunk(self, document: LoadedDocument) -> "AsyncIterator[dict]":
        """Chunk a document and return an async iterator of chunks.

        Args:
            document (LoadedDocument): The document to chunk.

        Returns:
            AsyncIterator[dict]: An async iterator of chunks.
        """
        ... 