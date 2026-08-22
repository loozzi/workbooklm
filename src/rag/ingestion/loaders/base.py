# /src/rag/ingestion/loaders/base.py

from pathlib import Path
from typing import Protocol

from rag.schemas import LoadedDocument, SourceMetadata


class LoaderProtocol(Protocol):
    """Parse one raw file into structured blocks (architecture.md §5.1).

    A Protocol rather than an ABC: implementations inherit nothing, so a test double
    is any object with a `load` method and adding a source type is a new class plus a
    line in `IngestionService._select_loader` — never a branch in a route handler.

    Deliberately synchronous. Parsing is CPU-bound, not I/O-bound; an `async def`
    here would be a lie that still blocks the event loop, and it would force every
    caller — including the eval harness and CLI scripts — into an async context for
    nothing. The worker runs loaders in a thread when it needs to yield.
    """

    def load(self, file_path: Path, metadata: SourceMetadata) -> LoadedDocument:
        """Parse the file at `file_path` into a LoadedDocument.

        `file_path` is a local path: the caller has already downloaded the object
        from storage. A loader never talks to S3/MinIO, and never touches the
        database — it is handed a file and plain metadata and returns a plain object.

        Raises:
            LoaderError: The file cannot be parsed. Never an HTTP exception.
        """
        ...
