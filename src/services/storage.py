# /src/services/storage.py

import asyncio
from pathlib import Path
from typing import IO, Any, Literal

import boto3
from botocore.client import BaseClient
from botocore.config import Config
from botocore.exceptions import ClientError

from config import StorageSettings

# S3 answers head_* with a bare 404 and get/delete_* with a named code. Collected
# in one place because to this class both only ever mean "no such object/bucket".
_NOT_FOUND_CODES = frozenset({"404", "NotFound", "NoSuchKey", "NoSuchBucket"})
_ALREADY_OWNED_CODES = frozenset({"BucketAlreadyOwnedByYou", "BucketAlreadyExists"})

# delete_objects takes at most 1000 keys per call — a limit of the S3 API itself.
_DELETE_BATCH = 1000


def _error_code(exc: ClientError) -> str:
    return str(exc.response.get("Error", {}).get("Code", ""))


class ObjectStorage:
    """S3/MinIO client with an explicit lifecycle, shaped like Database and VectorStore.

    boto3 is synchronous, so every network call goes through asyncio.to_thread: the
    API and the worker can await it without blocking the event loop. boto3.client()
    itself runs in a thread too, since it blocks for a while loading the JSON files
    describing the service.

    Whoever opens it closes it: the API from its lifespan, the worker from
    on_startup/on_shutdown, the CLI via `async with`. No global state.
    """

    def __init__(self, settings: StorageSettings) -> None:
        self._settings = settings
        self._client: BaseClient | None = None

    # ── lifecycle ─────────────────────────────────────────────────────────────

    async def connect(self) -> None:
        """Build the client, then make sure the bucket exists. Calling it again is a no-op."""
        if self._client is not None:
            return
        self._client = await asyncio.to_thread(self._build_client)
        try:
            await self._ensure_bucket()
        except Exception:
            await self.close()
            raise

    def _build_client(self) -> BaseClient:
        settings = self._settings
        config = Config(
            region_name=settings.region,
            # MinIO serves path-style only; AWS accepts both, so setting it is harmless.
            # With no custom endpoint, let boto3 choose (virtual-host style on AWS).
            s3={"addressing_style": "path"} if settings.endpoint else {},
            retries={"max_attempts": 3, "mode": "standard"},
        )
        return boto3.client(
            "s3",
            endpoint_url=settings.endpoint,
            aws_access_key_id=settings.access_key,
            aws_secret_access_key=settings.secret_key,
            config=config,
        )

    async def _ensure_bucket(self) -> None:
        """Create the bucket if it is missing.

        Head first, create second: in production, where the bucket already exists,
        CreateBucket is never called, so an IAM role limited to reading and writing
        objects still works.
        """
        client = self.client
        bucket = self._settings.bucket
        try:
            await asyncio.to_thread(client.head_bucket, Bucket=bucket)
            return
        except ClientError as exc:
            if _error_code(exc) not in _NOT_FOUND_CODES:
                raise

        params: dict[str, Any] = {"Bucket": bucket}
        if self._settings.region != "us-east-1":
            # us-east-1 is the one region that must NOT carry a LocationConstraint.
            params["CreateBucketConfiguration"] = {"LocationConstraint": self._settings.region}
        try:
            await asyncio.to_thread(client.create_bucket, **params)
        except ClientError as exc:
            # Two workers starting together means one loses the race — that is fine.
            if _error_code(exc) not in _ALREADY_OWNED_CODES:
                raise

    async def close(self) -> None:
        if self._client is None:
            return
        client, self._client = self._client, None
        await asyncio.to_thread(client.close)

    @property
    def client(self) -> BaseClient:
        if self._client is None:
            raise RuntimeError("ObjectStorage.connect() must be awaited before using client")
        return self._client

    @property
    def bucket(self) -> str:
        return self._settings.bucket

    async def ping(self) -> bool:
        """True if the bucket answers. Swallows errors because this is a health check."""
        client = self.client
        try:
            await asyncio.to_thread(client.head_bucket, Bucket=self._settings.bucket)
        except Exception:
            return False
        return True

    # ── key layout (§4.3) ─────────────────────────────────────────────────────

    @staticmethod
    def key_for(notebook_id: object, source_id: object, filename: str) -> str:
        """The key of an original file: `{notebook_id}/{source_id}/{filename}`.

        The filename is kept intact for debuggability; the source_id directory
        prevents name collisions.
        """
        return f"{notebook_id}/{source_id}/{filename}"

    @staticmethod
    def prefix_for(notebook_id: object, source_id: object | None = None) -> str:
        """The prefix of a whole notebook, or of one source inside it."""
        if source_id is None:
            return f"{notebook_id}/"
        return f"{notebook_id}/{source_id}/"

    # ── object operations ─────────────────────────────────────────────────────

    async def put(
        self,
        key: str,
        data: bytes | IO[bytes],
        content_type: str | None = None,
    ) -> None:
        """Write an object. `data` is bytes or a file object opened in binary mode."""
        params: dict[str, Any] = {"Bucket": self._settings.bucket, "Key": key, "Body": data}
        if content_type:
            params["ContentType"] = content_type
        await asyncio.to_thread(self.client.put_object, **params)

    async def get(self, key: str) -> bytes:
        """Read a whole object into memory. Use download() for large files."""
        client = self.client
        bucket = self._settings.bucket

        def _read() -> bytes:
            response = client.get_object(Bucket=bucket, Key=key)
            with response["Body"] as body:
                return body.read()

        return await asyncio.to_thread(_read)

    async def download(self, key: str, dest: Path) -> None:
        """Fetch an object to disk — the worker's path before it runs ingestion."""
        client = self.client
        bucket = self._settings.bucket

        def _download() -> None:
            dest.parent.mkdir(parents=True, exist_ok=True)
            client.download_file(bucket, key, str(dest))

        await asyncio.to_thread(_download)

    async def exists(self, key: str) -> bool:
        try:
            await asyncio.to_thread(
                self.client.head_object, Bucket=self._settings.bucket, Key=key
            )
        except ClientError as exc:
            if _error_code(exc) in _NOT_FOUND_CODES:
                return False
            raise
        return True

    async def delete(self, key: str) -> None:
        """Delete one object. S3 treats deleting a missing key as success."""
        await asyncio.to_thread(
            self.client.delete_object, Bucket=self._settings.bucket, Key=key
        )

    async def delete_prefix(self, prefix: str) -> int:
        """Delete every object under `prefix` and return how many were deleted.

        Used when a notebook or a source is removed: the §4.3 layout exists precisely
        so this stays a single call. The whole loop runs in one thread because the
        paginator blocks.
        """
        client = self.client
        bucket = self._settings.bucket

        def _delete_all() -> int:
            deleted = 0
            batch: list[dict[str, str]] = []

            def flush() -> int:
                if not batch:
                    return 0
                response = client.delete_objects(
                    Bucket=bucket, Delete={"Objects": batch, "Quiet": True}
                )
                errors = response.get("Errors") or []
                if errors:
                    raise RuntimeError(f"Deleting prefix {prefix!r} partially failed: {errors}")
                count = len(batch)
                batch.clear()
                return count

            for page in client.get_paginator("list_objects_v2").paginate(
                Bucket=bucket, Prefix=prefix
            ):
                for obj in page.get("Contents") or []:
                    batch.append({"Key": obj["Key"]})
                    if len(batch) >= _DELETE_BATCH:
                        deleted += flush()
            deleted += flush()
            return deleted

        return await asyncio.to_thread(_delete_all)

    async def presigned_url(
        self,
        key: str,
        expires_in: int | None = None,
        method: Literal["get_object", "put_object"] = "get_object",
        inline_as: str | None = None,
    ) -> str:
        """A presigned URL letting a browser download (get) or upload (put) directly.

        No network call — boto3 signs locally — but it stays async for consistency
        with the rest of this class, and because signing reads credentials.

        `inline_as` signs response overrides (`response-content-type`,
        `response-content-disposition: inline`) into a GET, so the browser displays
        the object as that type instead of saving it. Overrides rather than the
        stored `ContentType`: an upload's is whatever the client claimed, and a
        `.md` saved as `application/octet-stream` would download rather than show.
        """
        params: dict[str, Any] = {"Bucket": self._settings.bucket, "Key": key}
        if inline_as is not None:
            params["ResponseContentType"] = inline_as
            params["ResponseContentDisposition"] = "inline"
        return await asyncio.to_thread(
            self.client.generate_presigned_url,
            ClientMethod=method,
            Params=params,
            ExpiresIn=expires_in if expires_in is not None else self._settings.presign_expires,
        )

    # ── context manager ───────────────────────────────────────────────────────

    async def __aenter__(self) -> "ObjectStorage":
        await self.connect()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()
