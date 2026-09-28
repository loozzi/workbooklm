# /src/services/chat_runner.py

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable

import structlog

from common.tracing import operation_span, trace_session
from services.chat_events import TERMINAL, ChatEvent, ErrorEvent, to_wire
from services.chat_stream import ChatStream

log = structlog.get_logger(__name__)


class StopSignal:
    """A request to wind an answer up early, which the producer honours when it can."""

    def __init__(self) -> None:
        self._event = asyncio.Event()

    @property
    def requested(self) -> bool:
        return self._event.is_set()

    def request(self) -> None:
        self._event.set()


AnswerProducer = Callable[[StopSignal], AsyncIterator[ChatEvent]]


class ChatRunner:
    """Owns the in-flight answer tasks of this process."""

    def __init__(self, stream: ChatStream) -> None:
        self._stream = stream
        self._running: dict[uuid.UUID, asyncio.Task] = {}
        self._stops: dict[uuid.UUID, StopSignal] = {}
        self._sessions: dict[uuid.UUID, uuid.UUID] = {}

    @property
    def active(self) -> int:
        """How many runs are in flight; zero once every run has ended."""
        return len(self._running)

    async def start(
        self,
        thread_id: uuid.UUID,
        produce: AnswerProducer,
        *,
        session_id: uuid.UUID | None = None,
        user_id: uuid.UUID | None = None,
    ) -> None:
        """Begin an answer. Returns as soon as the task is scheduled."""
        if thread_id in self._running:
            raise ValueError(f"thread {thread_id} is already running")

        stop = StopSignal()
        self._stops[thread_id] = stop
        if session_id is not None:
            self._sessions[thread_id] = session_id
        task = asyncio.create_task(
            self._run(thread_id, produce, stop, session_id=session_id, user_id=user_id),
            name=f"chat-run-{thread_id}",
        )
        self._running[thread_id] = task
        task.add_done_callback(lambda _: self._forget(thread_id))

    async def request_stop(self, thread_id: uuid.UUID, *, grace: float = 5.0) -> None:
        """Ask a run to finish early, and make sure it does."""
        stop = self._stops.get(thread_id)
        task = self._running.get(thread_id)
        if stop is None or task is None:
            return

        stop.request()
        _, pending = await asyncio.wait([task], timeout=grace)
        if pending:
            log.info("chat.stop.forced", thread_id=str(thread_id))
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def stop_requested(self, thread_id: uuid.UUID) -> bool:
        """Whether a stop has been asked for and the run has not ended yet."""
        stop = self._stops.get(thread_id)
        return stop is not None and stop.requested

    def session_is_busy(self, session_id: uuid.UUID) -> bool:
        """Whether a run is in flight on this chat session."""
        return session_id in self._sessions.values()

    def _forget(self, thread_id: uuid.UUID) -> None:
        self._running.pop(thread_id, None)
        self._stops.pop(thread_id, None)
        self._sessions.pop(thread_id, None)

    async def wait_for(self, thread_id: uuid.UUID) -> None:
        """Await one run if it is still in flight. For tests and for shutdown."""
        task = self._running.get(thread_id)
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)

    async def drain(self, *, timeout: float) -> None:
        """Let in-flight runs finish, then cancel whatever is left."""
        tasks = list(self._running.values())
        if not tasks:
            return
        _, pending = await asyncio.wait(tasks, timeout=timeout)
        if pending:
            log.info("chat.drain.timed_out", runs=len(pending))
        await self.shutdown()

    async def shutdown(self) -> None:
        """Cancel every run and wait for each to finish cancelling."""
        tasks = list(self._running.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._running.clear()
        self._stops.clear()
        self._sessions.clear()

    async def _run(
        self,
        thread_id: uuid.UUID,
        produce: AnswerProducer,
        stop: StopSignal,
        *,
        session_id: uuid.UUID | None = None,
        user_id: uuid.UUID | None = None,
    ) -> None:
        saw_terminal = False
        try:
            with trace_session(session_id, user_id), operation_span(
                "chat.answer", **{"workbooklm.thread_id": str(thread_id)}
            ):
                async for event in produce(stop):
                    await self._stream.publish(thread_id, *to_wire(event))
                    saw_terminal = isinstance(event, TERMINAL)
            if not saw_terminal:
                await self._fail(thread_id, "The answer ended without completing.")
        except asyncio.CancelledError:
            try:
                await self._fail(thread_id, "The answer was cancelled by a server shutdown.")
            except Exception:  # noqa: BLE001 - nothing useful to do while being cancelled
                log.warning("chat.run.cancel_notice_failed", thread_id=str(thread_id))
            raise
        except Exception as exc:
            log.exception("chat.run.failed", thread_id=str(thread_id))
            await self._fail(thread_id, str(exc))

    async def _fail(self, thread_id: uuid.UUID, message: str) -> None:
        await self._stream.publish(thread_id, *to_wire(ErrorEvent(message=message)))
