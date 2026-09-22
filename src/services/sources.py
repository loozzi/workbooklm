# /src/services/sources.py
"""Everything between a submitted source — a file or a URL — and an enqueued job.

This lives outside the route for two reasons. The rules it enforces — size, format,
per-notebook dedupe, the source limit — are the *same* rules whatever submits the
file, so the add-url path and any future CLI import must not reimplement them from
memory. And they are testable without HTTP: a fake storage and a fake queue are
enough, where the route form needs a client, a multipart body and an auth header.

It raises `ApiError` rather than a private exception type: the codes are the contract
clients branch on (`SOURCE_DUPLICATE` → tell the user which file, `SOURCE_TOO_LARGE`
→ show the limit), and a second taxonomy translated at the boundary would be two
places to keep in step for no gain. `repo/` already reaches into `api.dependencies`
for the same practical reason.
"""

import hashlib
import uuid
from typing import Annotated, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import Depends, status

from api.dependencies import QueueDep, SessionDep, SettingsDep, StorageDep
from api.errors import (
    SOURCE_DUPLICATE,
    SOURCE_INVALID_URL,
    SOURCE_LIMIT_REACHED,
    SOURCE_TOO_LARGE,
    SOURCE_UNSUPPORTED_TYPE,
    SOURCE_UPLOAD_FAILED,
    ApiError,
)
from models.source import Source, SourceType, source_type_for_filename
from repo.sources import SourceDep
from services.storage import ObjectStorage

# The length of `sources.filename`, which is where a web source's URL is stored — so
# the cap is on the *normalized* URL as well as on what was submitted.
MAX_URL_CHARS = 500

# Query parameters that identify a click, not a document. Dropping them is what makes
# the same article shared from a newsletter and from a search result one source.
_TRACKING_PARAMS = frozenset({"fbclid", "gclid", "mc_eid"})
_DEFAULT_PORTS = {"http": 80, "https": 443}


class InvalidUrl(ValueError):
    """A submitted URL that cannot become a web source. The message is user-facing."""


def normalize_url(raw: str) -> str:
    """The canonical form of a submitted URL — the string a web source's
    `content_hash` is computed over, and so the exact meaning of "this link is
    already in the notebook" (architecture.md §6.2, D23).

    Deliberately syntactic: no redirect following, no `www.` folding, no fetch. Two
    URLs that differ after these rules are two sources even if they serve one article,
    because anything cleverer needs the network, and this runs inside the request.

    Raises:
        InvalidUrl: not http(s), no host, credentials in the URL, a bad port, or
            longer than `MAX_URL_CHARS`.
    """
    text = raw.strip()
    if len(text) > MAX_URL_CHARS:
        raise InvalidUrl(f"URL is longer than {MAX_URL_CHARS} characters.")
    try:
        parts = urlsplit(text)
        port = parts.port  # parses lazily, and raises on "99999" or "abc"
    except ValueError as exc:
        raise InvalidUrl("URL could not be parsed.") from exc

    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS:
        raise InvalidUrl("Only http and https URLs can be added.")
    host = parts.hostname  # lowercased, IPv6 brackets removed
    if not host:
        raise InvalidUrl("URL has no host.")
    # Rejected rather than stripped: the URL is stored as the source's name and shown
    # to anyone who can open the notebook, and silently dropping the credentials
    # would fetch a different page than the one the user meant.
    if parts.username is not None or parts.password is not None:
        raise InvalidUrl("URLs with a username or password cannot be added.")

    netloc = f"[{host}]" if ":" in host else host
    if port is not None and port != _DEFAULT_PORTS[scheme]:
        netloc = f"{netloc}:{port}"

    # One trailing slash off a non-empty path, which also folds a bare "/" into "",
    # so `https://example.com/` and `https://example.com` are the same link.
    path = parts.path[:-1] if parts.path.endswith("/") else parts.path

    params = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in _TRACKING_PARAMS
    ]
    # Sorted by key only, and stably: `?a=2&a=1` keeps its order, because for a
    # repeated key the order can be the meaning.
    params.sort(key=lambda kv: kv[0])
    query = urlencode(params)

    normalized = urlunsplit((scheme, netloc, path, query, ""))
    if len(normalized) > MAX_URL_CHARS:
        raise InvalidUrl(f"URL is longer than {MAX_URL_CHARS} characters.")
    return normalized


class UploadedFile(Protocol):
    """What this service needs of an upload — which `fastapi.UploadFile` satisfies.

    A Protocol rather than the FastAPI type so the service can be driven from a CLI
    or a test with any object that reads bytes, and so nothing here depends on how
    the bytes arrived.
    """

    filename: str | None
    content_type: str | None
    size: int | None

    async def read(self, size: int = -1) -> bytes: ...
    async def seek(self, offset: int) -> None: ...


class SourceIntakeService:
    """Validates, stores and registers one submitted source — a file or a URL.

    Holds no state between calls; every dependency is injected so a test can watch
    what was written and enqueued.
    """

    def __init__(
        self,
        session: SessionDep,
        source_repo: SourceDep,
        storage: StorageDep,
        queue: QueueDep,
        settings: SettingsDep,
    ) -> None:
        self.session = session
        self.source_repo = source_repo
        self.storage = storage
        self.queue = queue
        self.settings = settings

    async def accept_upload(self, notebook_id: uuid.UUID, file: UploadedFile) -> Source:
        """Run every check, store the bytes, write the row, enqueue the job.

        The order is not arbitrary: the cheap rejections come before the file is read
        at all, and the object is written before the row is committed (architecture.md
        §4.3) so a crash in between leaves an invisible orphan blob rather than a
        visible source pointing at nothing.
        """
        size = await self._file_size(file)
        self._reject_oversized(size)
        source_type = self._resolve_type(file.filename)

        content = await file.read()
        await file.seek(0)
        content_hash = hashlib.sha256(content).hexdigest()
        await self._reject_duplicate(notebook_id, content_hash)
        await self._reject_over_limit(notebook_id)

        return await self._store_and_register(
            notebook_id=notebook_id,
            file=file,
            content=content,
            content_hash=content_hash,
            source_type=source_type,
            size=size,
        )

    async def accept_url(self, notebook_id: uuid.UUID, url: str) -> Source:
        """Validate and normalize a URL, write a `pending` web row, enqueue the job.

        Nothing is fetched here (architecture.md §6.2): the fetch — and with it the
        SSRF guards, the size cap and the redirect cap — happens in the worker, and a
        page that cannot be read ends as `failed` like any other ingestion failure.
        So the row is written with `file_size_bytes = 0` and a *reserved*
        `storage_key` with no object behind it; the worker archives the page and
        corrects both (`SourceRepository.record_archive`).
        """
        try:
            normalized = normalize_url(url)
        except InvalidUrl as exc:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT, SOURCE_INVALID_URL, str(exc)
            ) from exc

        content_hash = hashlib.sha256(normalized.encode()).hexdigest()
        await self._reject_duplicate(notebook_id, content_hash)
        await self._reject_over_limit(notebook_id)

        source_id = uuid.uuid4()
        source = await self.source_repo.create_pending(
            source_id=source_id,
            notebook_id=notebook_id,
            filename=normalized,
            source_type=SourceType.WEB,
            content_hash=content_hash,
            file_size_bytes=0,
            # `.html` is a placeholder: the worker names the archive after what the
            # fetch returned (HTML, or Markdown from the jina method).
            storage_key=ObjectStorage.key_for(notebook_id, source_id, "source.html"),
        )
        await self.session.commit()
        # After the commit, as for uploads: a worker must find the row it was sent.
        await self.queue.enqueue_job(func_name="ingest_source", source_id=str(source.id))
        return source

    # ── the rules ─────────────────────────────────────────────────────────────

    @staticmethod
    async def _file_size(file: UploadedFile) -> int:
        """The declared size, or the measured one when the client declared none."""
        if file.size is not None:
            return int(file.size)
        measured = len(await file.read())
        await file.seek(0)
        return measured

    def _reject_oversized(self, size: int) -> None:
        if size <= self.settings.ingestion.max_file_size_bytes:
            return
        raise ApiError(
            status.HTTP_413_CONTENT_TOO_LARGE,
            SOURCE_TOO_LARGE,
            "Uploaded file exceeds the maximum allowed size of "
            f"{self.settings.ingestion.max_file_size_mb} MB.",
        )

    def _resolve_type(self, filename: str | None) -> SourceType:
        """From the filename, not from `content_type`: the header is client-supplied
        and unverifiable. One lookup answers both "is this supported?" and "which
        loader reads it?", so the two can never disagree.
        """
        source_type = source_type_for_filename(filename)
        allowed = self.settings.ingestion.allowed_source_types
        if source_type is None or source_type.value not in allowed:
            raise ApiError(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                SOURCE_UNSUPPORTED_TYPE,
                f"Uploaded file '{filename}' is not a supported format.",
            )
        return source_type

    async def _reject_duplicate(self, notebook_id: uuid.UUID, content_hash: str) -> None:
        """Per notebook, not global (D18): two users may hold the same document.

        For a web source the hash is of the normalized URL, so this is "the same
        link", not "the same page" (D23).
        """
        if not await self.source_repo.is_duplicated(notebook_id, content_hash):
            return
        raise ApiError(
            status.HTTP_409_CONFLICT,
            SOURCE_DUPLICATE,
            "A source with the same content already exists in this notebook.",
        )

    async def _reject_over_limit(self, notebook_id: uuid.UUID) -> None:
        count = await self.source_repo.count_for_notebook(notebook_id)
        if count < self.settings.ingestion.max_sources_per_notebook:
            return
        raise ApiError(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            SOURCE_LIMIT_REACHED,
            "The notebook has reached its source limit.",
        )

    # ── the writes ────────────────────────────────────────────────────────────

    async def _store_and_register(
        self,
        *,
        notebook_id: uuid.UUID,
        file: UploadedFile,
        content: bytes,
        content_hash: str,
        source_type: SourceType,
        size: int,
    ) -> Source:
        """Object first, row second, job third.

        The job is enqueued only after the commit: a worker that picked the id up
        before it existed in Postgres would fail to find its own source.
        """
        source_id = uuid.uuid4()
        storage_key = ObjectStorage.key_for(notebook_id, source_id, file.filename)
        try:
            await self.storage.put(storage_key, content, content_type=file.content_type)
            source = await self.source_repo.create_pending(
                source_id=source_id,
                notebook_id=notebook_id,
                filename=file.filename,
                source_type=source_type,
                content_hash=content_hash,
                file_size_bytes=size,
                storage_key=storage_key,
            )
            await self.session.commit()
        except Exception as exc:
            # The blob is the half that nothing points at, so it is the half to undo.
            await self.storage.delete(storage_key)
            raise ApiError(
                status.HTTP_500_INTERNAL_SERVER_ERROR,
                SOURCE_UPLOAD_FAILED,
                "Failed to upload the source file.",
                details={"error": str(exc)},
            ) from exc

        await self.queue.enqueue_job(func_name="ingest_source", source_id=str(source.id))
        return source


def get_source_intake(
    session: SessionDep,
    source_repo: SourceDep,
    storage: StorageDep,
    queue: QueueDep,
    settings: SettingsDep,
) -> SourceIntakeService:
    """Dependency to get the source intake service."""
    return SourceIntakeService(session, source_repo, storage, queue, settings)


SourceIntakeDep = Annotated[SourceIntakeService, Depends(get_source_intake)]

