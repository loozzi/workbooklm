# /tests/integration/test_chat_stream_e2e.py
"""ChatStream against a real Redis: blocking reads, resume, and expiry.

Run `docker compose --env-file src/.env -f docker/docker-compose-dev.yaml up -d redis`
first. Without Redis the whole file skips instead of failing.

The unit tests pin what gets written; only a real server shows the two properties the
gateway depends on — that a reader parked on XREAD wakes when a token is published
seconds later (no polling loop), and that a thread nobody returns for expires.
"""

import asyncio
import socket
import uuid
from collections.abc import AsyncIterator
from urllib.parse import urlparse

import pytest

from config import get_settings
from services.chat_stream import ChatStream


def _reachable(dsn: str | None) -> bool:
    if not dsn:
        return False
    parsed = urlparse(dsn)
    try:
        with socket.create_connection((parsed.hostname or "localhost", parsed.port or 6379), 1):
            return True
    except OSError:
        return False


live_settings = get_settings()

if not _reachable(live_settings.queue.dsn):
    pytest.skip("Redis is not reachable", allow_module_level=True)


@pytest.fixture
async def stream() -> AsyncIterator[ChatStream]:
    chat_stream = ChatStream(
        live_settings.queue.dsn,
        ttl_seconds=60,
        key_prefix=f"test:chat:{uuid.uuid4().hex[:8]}:",
    )
    await chat_stream.connect()
    yield chat_stream
    await chat_stream.close()


async def test_a_parked_reader_wakes_on_the_next_token(stream: ChatStream) -> None:
    """The whole reason for a blocking read: no polling, no fixed-interval latency."""
    thread_id = uuid.uuid4()

    async def publish_shortly() -> None:
        await asyncio.sleep(0.2)
        await stream.publish(thread_id, "token", {"text": "late"})

    publisher = asyncio.create_task(publish_shortly())
    events = await stream.read(thread_id, last_id="0", block_ms=3000)
    await publisher

    assert [event.event for event in events] == ["token"]


async def test_a_reader_that_missed_everything_still_gets_it_all(stream: ChatStream) -> None:
    """Disconnect during the answer, reconnect after it finished: nothing is lost."""
    thread_id = uuid.uuid4()
    await stream.publish(thread_id, "status", {"stage": "generating"})
    await stream.publish(thread_id, "token", {"text": "answer"})
    await stream.publish(thread_id, "done", {"message_id": str(uuid.uuid4())})

    replay = await stream.read(thread_id, last_id="0")

    assert [event.event for event in replay] == ["status", "token", "done"]


async def test_resume_from_the_last_rendered_id(stream: ChatStream) -> None:
    thread_id = uuid.uuid4()
    await stream.publish(thread_id, "token", {"text": "one"})
    first = await stream.read(thread_id, last_id="0")
    await stream.publish(thread_id, "token", {"text": "two"})
    await stream.publish(thread_id, "done", {"message_id": str(uuid.uuid4())})

    rest = await stream.read(thread_id, last_id=first[-1].id)

    assert [event.event for event in rest] == ["token", "done"]


async def test_a_thread_carries_an_expiry(stream: ChatStream) -> None:
    """Set on every publish, so an abandoned thread leaves Redis on its own."""
    thread_id = uuid.uuid4()
    await stream.publish(thread_id, "token", {"text": "one"})

    ttl = await stream.client.ttl(stream.key_for(thread_id))

    assert 0 < ttl <= 60


async def test_dropping_a_thread_removes_it(stream: ChatStream) -> None:
    thread_id = uuid.uuid4()
    await stream.publish(thread_id, "token", {"text": "one"})

    await stream.drop(thread_id)

    assert await stream.read(thread_id, last_id="0") == []
