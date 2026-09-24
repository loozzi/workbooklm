# /src/services/chat_stream.py
"""The event log behind one answer: a Redis Stream per chat thread.

An SSE response used to *be* the generation — the tokens existed only while the
request was open, so a phone locking its screen lost the answer that was already
being paid for. Here the run writes into a stream keyed by `thread_id` and the HTTP
endpoint is only a reader, so a client that disconnects reconnects with the last id
it rendered and gets the rest (D35).

A Stream rather than Pub/Sub because Pub/Sub has no history: a two-second reconnect
would lose exactly the two seconds of tokens it was meant to recover. Rather than a
List because a list entry is consumed by whoever reads it first — two tabs on one
thread would split the answer between them instead of both seeing all of it.

Lifecycle is the same shape as every other client here (`connect`/`close`/`ping`),
so it can be registered in MANAGED_CLIENTS and probed by /health like the rest.
"""

import json
import uuid
from dataclasses import dataclass

from redis.asyncio import Redis

# The event names the API promises. `token`/`citation`/`done` are the contract in
# architecture.md §7.2; `status` and `error` complete it (D35). Kept here, next to
# the transport, because the runner writes them and the SSE route re-emits them —
# neither should hold its own private copy of the vocabulary.
EVENT_TOKEN = "token"
EVENT_CITATION = "citation"
EVENT_STATUS = "status"
EVENT_DONE = "done"
EVENT_ERROR = "error"
# Once per session, on the thread of its first question, just before `done`: the
# session's generated title (D37). Not terminal.
EVENT_TITLE = "title"
# The text is final and persisted; the run is only scoring citations now. Not
# terminal — `done` still follows — but a client may treat the answer as finished
# here: re-enable the composer, stop the typing indicator. Sent exactly once per
# successful answer, before any `citation_verified`.
EVENT_ANSWERED = "answered"
# One citation again, scored — replaces the `citation` with the same `index`, which
# was sent with `pending: true`. Only after `answered`, only before `done`.
EVENT_CITATION_VERIFIED = "citation_verified"
# The follow-up questions to offer under this answer, generated from its final text.
# At most once, after `answered` and before `done`; absent when none were generated
# (a stopped answer, suggestions off, a failed call). Not terminal.
EVENT_SUGGESTIONS = "suggestions"

# An answer ends exactly once, in one of two ways. A reader that sees either stops;
# anything else means more is coming.
TERMINAL_EVENTS = frozenset({EVENT_DONE, EVENT_ERROR})


@dataclass(frozen=True, slots=True)
class StreamEvent:
    """One entry, as SSE will send it.

    `data` stays the JSON *text* that was written rather than a parsed dict: the
    route echoes it verbatim, so no field can be renamed or reordered in transit
    between what the run produced and what the browser parses.
    """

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

    # ── lifecycle ─────────────────────────────────────────────────────────────

    async def connect(self) -> None:
        if self._client is not None:
            return
        # decode_responses so entries come back as str: everything written here is
        # JSON text, and decoding once at the edge keeps the rest of the file free
        # of bytes-vs-str handling.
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

    # ── writing ───────────────────────────────────────────────────────────────

    async def publish(self, thread_id: uuid.UUID, event: str, data: dict) -> str:
        """Append one event and push the thread's expiry out. Returns its stream id.

        The TTL is refreshed on every write rather than set once at creation: a long
        answer must not expire mid-sentence, and a thread nobody ever reads back must
        not sit in Redis forever. Whichever happens last decides.
        """
        key = self.key_for(thread_id)
        entry_id = await self.client.xadd(key, {"event": event, "data": json.dumps(data)})
        await self.client.expire(key, self._ttl_seconds)
        return entry_id

    async def set_meta(self, thread_id: uuid.UUID, meta: dict[str, str]) -> None:
        """Record who a thread belongs to, next to the thread's own events.

        In Redis rather than Postgres because a thread is exactly as durable as its
        events: both expire together, and a row that outlived the stream it describes
        would authorise a read of something that is no longer there.
        """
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

    # ── reading ───────────────────────────────────────────────────────────────

    async def read(
        self, thread_id: uuid.UUID, *, last_id: str = "0", block_ms: int = 0, count: int = 100
    ) -> list[StreamEvent]:
        """Events after `last_id`, oldest first.

        `last_id="0"` replays the thread from the beginning, which is what a fresh
        connection wants, and what a reconnect *without* a remembered id falls back
        to — re-rendering an answer is harmless, losing half of it is not.

        `block_ms=0` returns immediately; a positive value waits that long for the
        next event, which is how the SSE route idles without polling.
        """
        response = await self.client.xread(
            streams={self.key_for(thread_id): last_id},
            count=count,
            block=block_ms or None,
        )
        if not response:
            return []
        # One stream was asked for, so one comes back.
        _, entries = response[0]
        return [
            StreamEvent(id=entry_id, event=fields["event"], data=fields["data"])
            for entry_id, fields in entries
        ]
