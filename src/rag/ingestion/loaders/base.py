# /src/rag/ingestion/loaders/base.py

from pathlib import Path
from typing import Protocol

from rag.schemas import FetchedPage, LoadedDocument, SourceMetadata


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

    def load(self, file_path: Path, metadata: SourceMetadata, *args, **kwargs) -> LoadedDocument:
        """Parse the file at `file_path` into a LoadedDocument.

        `file_path` is a local path: the caller has already downloaded the object
        from storage. A loader never talks to S3/MinIO, and never touches the
        database — it is handed a file and plain metadata and returns a plain object.

        Raises:
            LoaderError: The file cannot be parsed. Never an HTTP exception.
        """
        ...



class FetcherProtocol(Protocol):
    """Retrieve a document that does not exist as a file when the job starts.

    Separate from `LoaderProtocol` rather than a fourth method on it, because a PDF
    and a text file have nothing to fetch: folding it in would force every loader to
    carry a stub that raises, and `hasattr(loader, "fetch")` would stop meaning
    anything. `WebLoader` implements both — it owns the retrieval as well as the
    parse (D24) — and it is the only implementation today.

    Async, unlike `load()`. Parsing is CPU-bound and an `async def` there would be a
    lie that still blocks the event loop; a fetch is I/O the caller's loop genuinely
    wants to yield on, and a headless-browser backend is async-only.

    The caller archives `FetchedPage.content` to object storage and then calls
    `load()` on the archived file. Fetching and parsing stay separate so a re-ingest
    reproduces the document as it was retrieved, rather than silently substituting
    whatever the URL serves that day.
    """

    async def fetch(self, url: str, *args, **kwargs) -> FetchedPage:
        """Retrieve the bytes at `url`, unmodified, plus what is needed to parse them.

        Implementations own the rules of retrieval — timeout, redirect policy, size
        cap, private-address blocklist, user agent — because those are properties of
        reading that kind of document, and a caller left to supply them would get
        them slightly different every time.

        Raises:
            LoaderError: The document cannot be fetched. Never an HTTP exception.
        """
        ...
