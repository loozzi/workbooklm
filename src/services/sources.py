# /src/services/sources.py
"""Everything between an uploaded file and an enqueued ingestion job.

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

from fastapi import Depends, status

from api.dependencies import QueueDep, SessionDep, SettingsDep, StorageDep
from api.errors import (
    SOURCE_DUPLICATE,
    SOURCE_LIMIT_REACHED,
    SOURCE_TOO_LARGE,
    SOURCE_UNSUPPORTED_TYPE,
    SOURCE_UPLOAD_FAILED,
    ApiError,
)
from models.source import Source, SourceType, source_type_for_filename
from repo.sources import SourceDep
from services.storage import ObjectStorage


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
    """Validates, stores and registers one uploaded file.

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
        """Per notebook, not global (D18): two users may hold the same document."""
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

