# /tests/integration/test_storage.py
"""ObjectStorage against a real MinIO.

Run `docker compose --env-file src/.env -f docker/docker-compose-dev.yaml up -d minio`
first. Without MinIO the whole file skips instead of failing — an integration test
that goes red for missing infrastructure tells you nothing.
"""

import asyncio
import socket
import uuid
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import urlopen

import pytest

from config import StorageSettings, get_settings
from services.storage import ObjectStorage


def _reachable(endpoint: str | None) -> bool:
    if not endpoint:
        return False
    parsed = urlparse(endpoint)
    host = parsed.hostname or "localhost"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


async def _drop_bucket(settings: StorageSettings) -> None:
    async with ObjectStorage(settings) as store:
        await store.delete_prefix("")
        await asyncio.to_thread(store.client.delete_bucket, Bucket=store.bucket)


@pytest.fixture(scope="module")
def settings():
    """The real settings, but a bucket of its own per run so dev data is left alone."""
    base = get_settings().storage
    if not _reachable(base.endpoint):
        pytest.skip(f"No object storage reachable at {base.endpoint!r}")
    scoped = base.model_copy(update={"bucket": f"test-workbooklm-{uuid.uuid4().hex[:8]}"})
    yield scoped
    asyncio.run(_drop_bucket(scoped))


@pytest.fixture
async def storage(settings: StorageSettings):
    """A connected store, and a clean bucket for every test."""
    async with ObjectStorage(settings) as store:
        yield store
        await store.delete_prefix("")


async def test_connect_creates_the_bucket_and_ping_sees_it(storage: ObjectStorage) -> None:
    assert await storage.ping() is True


async def test_connecting_twice_is_a_noop(settings: StorageSettings) -> None:
    store = ObjectStorage(settings)
    await store.connect()
    client = store.client
    await store.connect()  # bucket already there — head finds it, no second create
    assert store.client is client
    await store.close()


async def test_put_then_get_returns_the_same_bytes(storage: ObjectStorage) -> None:
    key = storage.key_for(uuid.uuid4(), uuid.uuid4(), "báo cáo.pdf")
    await storage.put(key, b"%PDF-1.7 original content", content_type="application/pdf")

    assert await storage.get(key) == b"%PDF-1.7 original content"

    head = storage.client.head_object(Bucket=storage.bucket, Key=key)
    assert head["ContentType"] == "application/pdf"


async def test_download_writes_the_file_and_creates_parent_dirs(
    storage: ObjectStorage, tmp_path: Path
) -> None:
    key = storage.key_for(uuid.uuid4(), uuid.uuid4(), "notes.txt")
    await storage.put(key, b"downloaded fine")

    dest = tmp_path / "no/such/dir/yet/notes.txt"
    await storage.download(key, dest)

    assert dest.read_bytes() == b"downloaded fine"


async def test_exists_before_and_after_delete(storage: ObjectStorage) -> None:
    key = storage.key_for(uuid.uuid4(), uuid.uuid4(), "temp.txt")
    assert await storage.exists(key) is False

    await storage.put(key, b"x")
    assert await storage.exists(key) is True

    await storage.delete(key)
    assert await storage.exists(key) is False


async def test_deleting_a_missing_key_still_succeeds(storage: ObjectStorage) -> None:
    await storage.delete("no/such/file.txt")


async def test_delete_prefix_only_touches_its_own_notebook(storage: ObjectStorage) -> None:
    mine, other = uuid.uuid4(), uuid.uuid4()
    source_a, source_b = uuid.uuid4(), uuid.uuid4()

    await storage.put(storage.key_for(mine, source_a, "a.txt"), b"a")
    await storage.put(storage.key_for(mine, source_b, "b.txt"), b"b")
    kept = storage.key_for(other, uuid.uuid4(), "c.txt")
    await storage.put(kept, b"c")

    assert await storage.delete_prefix(storage.prefix_for(mine)) == 2
    assert await storage.exists(kept) is True


async def test_delete_prefix_of_one_source_spares_the_other(storage: ObjectStorage) -> None:
    notebook, source_a, source_b = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await storage.put(storage.key_for(notebook, source_a, "a.txt"), b"a")
    kept = storage.key_for(notebook, source_b, "b.txt")
    await storage.put(kept, b"b")

    assert await storage.delete_prefix(storage.prefix_for(notebook, source_a)) == 1
    assert await storage.exists(kept) is True


async def test_delete_prefix_returns_0_when_nothing_matches(storage: ObjectStorage) -> None:
    assert await storage.delete_prefix(f"{uuid.uuid4()}/") == 0


async def test_presigned_url_serves_the_content(storage: ObjectStorage) -> None:
    key = storage.key_for(uuid.uuid4(), uuid.uuid4(), "public.txt")
    await storage.put(key, b"fetched through a presigned url")

    url = await storage.presigned_url(key, expires_in=60)

    with urlopen(url, timeout=5) as response:  # noqa: S310 — URL built by this test
        assert response.read() == b"fetched through a presigned url"


async def test_an_inline_url_is_served_as_the_type_it_was_signed_with(
    storage: ObjectStorage,
) -> None:
    """The viewer depends on the store honouring the signed response overrides."""
    key = storage.key_for(uuid.uuid4(), uuid.uuid4(), "notes.md")
    await storage.put(key, "# Tiêu đề".encode(), content_type="application/octet-stream")

    url = await storage.presigned_url(key, expires_in=60, inline_as="text/markdown; charset=utf-8")

    with urlopen(url, timeout=5) as response:  # noqa: S310 — URL built by this test
        assert response.headers["Content-Type"] == "text/markdown; charset=utf-8"
        assert response.headers["Content-Disposition"] == "inline"
        assert response.read().decode() == "# Tiêu đề"


async def test_using_client_before_connect_raises(settings: StorageSettings) -> None:
    store = ObjectStorage(settings)
    with pytest.raises(RuntimeError, match="connect()"):
        _ = store.client


async def test_closing_twice_is_a_noop(settings: StorageSettings) -> None:
    store = ObjectStorage(settings)
    await store.connect()
    await store.close()
    await store.close()


def test_key_and_prefix_follow_layout_43() -> None:
    assert ObjectStorage.key_for("nb", "src", "file.pdf") == "nb/src/file.pdf"
    assert ObjectStorage.prefix_for("nb") == "nb/"
    assert ObjectStorage.prefix_for("nb", "src") == "nb/src/"


def test_blank_endpoint_becomes_none() -> None:
    """S3 endpoint unset → None → boto3 falls back to AWS's default endpoint."""
    assert StorageSettings(endpoint="").endpoint is None
    assert StorageSettings().endpoint is None
    assert StorageSettings(endpoint="http://localhost:9000").endpoint == "http://localhost:9000"
