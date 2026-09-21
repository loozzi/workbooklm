# /tests/unit/services/test_chat_stream.py
"""ChatStream: the event log one answer is written to and read back from.

A fake Redis here, not a real one — what these pin is the shape of what gets written
(one entry per event, name and JSON payload separable) and the resume arithmetic,
both decided before anything leaves the process. Blocking reads and expiry against a
real server live in tests/integration/test_chat_stream_e2e.py.
"""

import json
import uuid

import pytest

from services.chat_stream import ChatStream, StreamEvent


class FakeRedis:
    """Enough of Redis Streams to exercise ChatStream: XADD, XREAD, EXPIRE, DEL."""

    def __init__(self) -> None:
        self.streams: dict[str, list[tuple[str, dict[str, str]]]] = {}
        self.expiries: dict[str, int] = {}
        self._sequence = 0

    async def xadd(self, key: str, fields: dict[str, str], **_: object) -> str:
        self._sequence += 1
        entry_id = f"1-{self._sequence}"
        self.streams.setdefault(key, []).append((entry_id, fields))
        return entry_id

    async def xread(
        self,
        streams: dict[str, str],
        count: int | None = None,
        block: int | None = None,
    ):
        out = []
        for key, last_id in streams.items():
            entries = [
                entry for entry in self.streams.get(key, []) if _after(entry[0], last_id)
            ]
            if count:
                entries = entries[:count]
            if entries:
                out.append((key, entries))
        return out

    async def expire(self, key: str, seconds: int) -> None:
        self.expiries[key] = seconds

    async def delete(self, key: str) -> None:
        self.streams.pop(key, None)


def _after(entry_id: str, last_id: str) -> bool:
    if last_id == "0":
        return True
    return tuple(int(part) for part in entry_id.split("-")) > tuple(
        int(part) for part in last_id.split("-")
    )


@pytest.fixture
def stream() -> ChatStream:
    chat_stream = ChatStream(dsn="redis://unused", ttl_seconds=600)
    chat_stream._client = FakeRedis()
    return chat_stream


THREAD = uuid.UUID("22222222-2222-2222-2222-222222222222")


@pytest.mark.asyncio
async def test_an_event_is_one_entry_with_its_name_and_payload(stream: ChatStream) -> None:
    await stream.publish(THREAD, "token", {"text": "Hello"})

    fake: FakeRedis = stream._client  # type: ignore[assignment]
    (_, fields) = fake.streams[stream.key_for(THREAD)][0]
    assert fields["event"] == "token"
    # The payload travels as JSON text, unchanged: the SSE endpoint re-emits it
    # verbatim rather than re-serialising, so a field cannot be renamed in transit.
    assert json.loads(fields["data"]) == {"text": "Hello"}


@pytest.mark.asyncio
async def test_reading_from_the_start_returns_everything_in_order(stream: ChatStream) -> None:
    await stream.publish(THREAD, "status", {"stage": "retrieving"})
    await stream.publish(THREAD, "token", {"text": "Hi"})
    await stream.publish(THREAD, "done", {"message_id": str(uuid.uuid4())})

    events = await stream.read(THREAD, last_id="0")

    assert [event.event for event in events] == ["status", "token", "done"]
    assert all(isinstance(event, StreamEvent) for event in events)


@pytest.mark.asyncio
async def test_resuming_returns_only_what_came_after(stream: ChatStream) -> None:
    """This is the reconnect: the client sends back the last id it rendered."""
    await stream.publish(THREAD, "token", {"text": "one"})
    seen = await stream.read(THREAD, last_id="0")
    await stream.publish(THREAD, "token", {"text": "two"})

    later = await stream.read(THREAD, last_id=seen[-1].id)

    assert [json.loads(event.data)["text"] for event in later] == ["two"]


@pytest.mark.asyncio
async def test_every_publish_pushes_the_expiry_out(stream: ChatStream) -> None:
    """A thread nobody comes back for must not live in Redis forever."""
    await stream.publish(THREAD, "token", {"text": "one"})

    fake: FakeRedis = stream._client  # type: ignore[assignment]
    assert fake.expiries[stream.key_for(THREAD)] == 600


@pytest.mark.asyncio
async def test_terminal_events_are_recognisable(stream: ChatStream) -> None:
    """The reader stops on these; anything else means the answer is still coming."""
    assert ChatStream.is_terminal("done") is True
    assert ChatStream.is_terminal("error") is True
    assert ChatStream.is_terminal("token") is False
    assert ChatStream.is_terminal("citation") is False
    assert ChatStream.is_terminal("status") is False
