# /src/services/chat_stream.py

import json
import uuid
from dataclasses import dataclass

from redis.asyncio import Redis

EVENT_TOKEN = "token"
EVENT_CITATION = "citation"
EVENT_STATUS = "status"
EVENT_DONE = "done"
EVENT_ERROR = "error"
EVENT_TITLE = "title"
EVENT_ANSWERED = "answered"
EVENT_CITATION_VERIFIED = "citation_verified"
EVENT_SUGGESTIONS = "suggestions"

TERMINAL_EVENTS = frozenset({EVENT_DONE, EVENT_ERROR})


@dataclass(frozen=True, slots=True)
class StreamEvent:
    """One entry, as SSE will send it."""

    id: str
    event: str
    data: str


class ChatStream:
    """Publishes and replays one thread's events."""

    def __init__(
        self, dsn: str, *, ttl_seconds: int = 3600, key_prefix: str = "chat:thread:"
    ) -> None:
        self._dsn = dsn
        self._ttl_seconds = ttl_seconds
        self._key_prefix = key_prefix
        self._client: Redis | None = None

    async def connect(self) -> None:
        if self._client is not None:
            return
        self._client = Redis.from_url(self._dsn, decode_responses=True)

    async def close(self) -> None:
        if self._client is None:
            return
        await self._client.aclose()
        self._client = None

    async def ping(self) -> bool:
        """True if Redis answers. Swallows errors because this is a health check."""
        try:
            return bool(await self.client.ping())
        except Exception:
            return False

    @property
    def client(self) -> Redis:
        if self._client is None:
            raise RuntimeError("ChatStream.connect() must be awaited before using client")
        return self._client

    def key_for(self, thread_id: uuid.UUID) -> str:
        return f"{self._key_prefix}{thread_id}"

    @staticmethod
    def is_terminal(event: str) -> bool:
        return event in TERMINAL_EVENTS

    async def publish(self, thread_id: uuid.UUID, event: str, data: dict) -> str:
        """Append one event and push the thread's expiry out. Returns its stream id."""
        key = self.key_for(thread_id)
        entry_id = await self.client.xadd(key, {"event": event, "data": json.dumps(data)})
        await self.client.expire(key, self._ttl_seconds)
        return entry_id

    async def set_meta(self, thread_id: uuid.UUID, meta: dict[str, str]) -> None:
        """Record who a thread belongs to, next to the thread's own events."""
        key = self._meta_key(thread_id)
        await self.client.hset(key, mapping=meta)
        await self.client.expire(key, self._ttl_seconds)

    async def get_meta(self, thread_id: uuid.UUID) -> dict[str, str]:
        """The thread's metadata, or `{}` when it never existed or has expired."""
        return await self.client.hgetall(self._meta_key(thread_id))

    def _meta_key(self, thread_id: uuid.UUID) -> str:
        return f"{self.key_for(thread_id)}:meta"

    async def drop(self, thread_id: uuid.UUID) -> None:
        """Delete a thread's events now, without waiting for the TTL."""
        await self.client.delete(self.key_for(thread_id))
        await self.client.delete(self._meta_key(thread_id))

    async def read(
        self, thread_id: uuid.UUID, *, last_id: str = "0", block_ms: int = 0, count: int = 100
    ) -> list[StreamEvent]:
        """Events after `last_id`, oldest first."""
        response = await self.client.xread(
            streams={self.key_for(thread_id): last_id},
            count=count,
            block=block_ms or None,
        )
        if not response:
            return []
        _, entries = response[0]
        return [
            StreamEvent(id=entry_id, event=fields["event"], data=fields["data"])
            for entry_id, fields in entries
        ]
