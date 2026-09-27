# /src/rag/ingestion/loaders/base.py

from pathlib import Path
from typing import Protocol

from rag.schemas import FetchedPage, LoadedDocument, SourceMetadata


class LoaderProtocol(Protocol):
    """Parse one raw file into structured blocks (architecture.md §5.1)."""

    def load(self, file_path: Path, metadata: SourceMetadata, *args, **kwargs) -> LoadedDocument:
        """Parse the file at `file_path` into a LoadedDocument."""
        ...


class FetcherProtocol(Protocol):
    """Retrieve a document that does not exist as a file when the job starts."""

    async def fetch(self, url: str, *args, **kwargs) -> FetchedPage:
        """Retrieve the bytes at `url`, unmodified, plus what is needed to parse them."""
        ...
