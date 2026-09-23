# /src/services/chat_runner.py
"""Runs an answer in the background and publishes it to the thread's stream.

The gateway moves generation out of the request (D35), which means the run is now a
task in the API process that nobody is awaiting. That is exactly the shape that leaks
— `asyncio.create_task` returns a handle the event loop holds only weakly, so a task
nobody keeps a reference to can be garbage collected mid-run — so every task started
here is held in `_running` until it finishes, and every exit path removes it again.

Two guarantees this class owes a reader parked on the stream:

1. **A thread always ends.** Crash, cancellation or a producer that simply stops all
   finish with a terminal event. A client waiting for `done` that never comes is
   worse than an error, because nothing tells it to stop waiting.
2. **Reading never affects running.** There is no reader count, no cancellation on
   disconnect. That is the property the whole gateway exists for.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable

import structlog

from common.tracing import operation_span, trace_session
from services.chat_stream import EVENT_ERROR, ChatStream

log = structlog.get_logger(__name__)

class StopSignal:
    """A request to wind an answer up early, which the producer honours when it can.

    Stopping is cooperative rather than `task.cancel()` because a cancelled task
    cannot yield again, and stopping is exactly the case where the run still has work
    to do: persist what was already said, then send `done`. A cancelled run would
    instead lose the text the user just watched arrive — the thing they pressed Stop
    to *keep*.
    """

    def __init__(self) -> None:
        self._event = asyncio.Event()

    @property
    def requested(self) -> bool:
        return self._event.is_set()

    def request(self) -> None:
        self._event.set()


# What a producer is: something that takes a stop signal and yields (event name,
# payload) pairs. A Protocol would add nothing — the shape is one callable returning
# one async iterator.
AnswerProducer = Callable[[StopSignal], AsyncIterator[tuple[str, dict]]]


class ChatRunner:
    """Owns the in-flight answer tasks of this process."""

    def __init__(self, stream: ChatStream) -> None:
        self._stream = stream
        self._running: dict[uuid.UUID, asyncio.Task] = {}
        self._stops: dict[uuid.UUID, StopSignal] = {}
        # Which chat session each in-flight thread belongs to. The route refuses a
        # second run on a session that already has one: two runs would race to move
        # `active_answer_id`, and the branch the user ends up on would depend on
        # which answer finished last.
        self._sessions: dict[uuid.UUID, uuid.UUID] = {}

    @property
    def active(self) -> int:
        """How many runs are in flight. Zero after every run ends — a number that only
        grows is the leak this class is written to prevent, and is assertable."""
        return len(self._running)

    async def start(
        self,
        thread_id: uuid.UUID,
        produce: AnswerProducer,
        *,
        session_id: uuid.UUID | None = None,
        user_id: uuid.UUID | None = None,
    ) -> None:
        """Begin an answer. Returns as soon as the task is scheduled.

        Refuses a thread that is already running: two producers writing one stream
        would interleave their tokens into a single unreadable answer, and the reader
        has no way to tell them apart.

        `user_id` is for tracing only. `session_id` is that too — it groups this
        answer's trace with the rest of its chat session in Phoenix
        (`trace_session`) — and is additionally what `session_is_busy` answers from.
        """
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
        # Removed by the callback rather than at the end of _run: a task cancelled
        # before its body resumes never reaches its own code, and the registry has to
        # empty anyway.
        task.add_done_callback(lambda _: self._forget(thread_id))

    async def request_stop(self, thread_id: uuid.UUID, *, grace: float = 5.0) -> None:
        """Ask a run to finish early, and make sure it does.

        Idempotent and silent about unknown threads: a second click, or a Stop that
        races the answer landing, is a no-op rather than an error — by the time the
        user sees the button the run may already be over.

        `grace` is the fallback. A producer parked on a slow provider call cannot see
        the signal, and Stop has to stop, so what is still running when the grace
        expires is cancelled — losing the partial answer, which is the worse outcome
        and therefore the second choice, not the first.
        """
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
        """Whether a stop has been asked for and the run has not ended yet.

        Public because "stopping" is a state a caller can legitimately be in the
        middle of — a status endpoint would report it, and a second Stop can skip
        the work.
        """
        stop = self._stops.get(thread_id)
        return stop is not None and stop.requested

    def session_is_busy(self, session_id: uuid.UUID) -> bool:
        """Whether a run is in flight on this chat session.

        Asked by the route before it starts another one. Racy by nature — the run it
        finds may end a microsecond later — but the window it closes is the one that
        matters: a user clicking Retry twice, or asking while an answer is still
        streaming.
        """
        return session_id in self._sessions.values()

    def _forget(self, thread_id: uuid.UUID) -> None:
        self._running.pop(thread_id, None)
        self._stops.pop(thread_id, None)
        self._sessions.pop(thread_id, None)

    async def wait_for(self, thread_id: uuid.UUID) -> None:
        """Await one run if it is still in flight. For tests and for shutdown."""
        task = self._running.get(thread_id)
        if task is not None:
            # return_exceptions so a failed run does not re-raise here: the failure
            # was already turned into an `error` event, which is where a caller is
            # meant to read it.
            await asyncio.gather(task, return_exceptions=True)

    async def drain(self, *, timeout: float) -> None:
        """Let in-flight runs finish, then cancel whatever is left.

        A deploy that kills an answer one token from `done` has thrown away tokens
        already paid for, and left a reader holding a thread that ends in `error` for
        no reason. The timeout is what keeps the courtesy bounded: a hung run must
        not hold the process open, so anything still going when the grace expires is
        cancelled exactly as `shutdown` would.
        """
        tasks = list(self._running.values())
        if not tasks:
            return
        _, pending = await asyncio.wait(tasks, timeout=timeout)
        if pending:
            log.info("chat.drain.timed_out", runs=len(pending))
        await self.shutdown()

    async def shutdown(self) -> None:
        """Cancel every run and wait for each to finish cancelling.

        Waiting is the point: cancel() only *requests* cancellation, and a process
        that exits without awaiting leaves "Task was destroyed but it is pending" and,
        worse, a half-written thread no client can distinguish from a slow one.
        """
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
            # The one span per answer. It belongs here rather than in the producer
            # because this is what owns the run from end to end — retrieval,
            # generation, persistence and the terminal event are all inside it, so
            # a trace shows the whole answer including the parts that are not LLM
            # calls. A no-op when tracing is off.
            # `trace_session` outside the span, so the root itself carries
            # `session.id` — the attribute Phoenix's Sessions view groups by.
            with trace_session(session_id, user_id), operation_span(
                "chat.answer", **{"workbooklm.thread_id": str(thread_id)}
            ):
                async for event, data in produce(stop):
                    await self._stream.publish(thread_id, event, data)
                    saw_terminal = ChatStream.is_terminal(event)
            if not saw_terminal:
                # The producer returned without saying how it ended. That is its bug,
                # but the reader is the one who would hang for it.
                await self._fail(thread_id, "The answer ended without completing.")
        except asyncio.CancelledError:
            # Best effort: the loop may already be closing, and a failure to publish
            # here must not replace the cancellation with a different exception.
            try:
                await self._fail(thread_id, "The answer was cancelled by a server shutdown.")
            except Exception:  # noqa: BLE001 - nothing useful to do while being cancelled
                log.warning("chat.run.cancel_notice_failed", thread_id=str(thread_id))
            raise
        except Exception as exc:
            log.exception("chat.run.failed", thread_id=str(thread_id))
            await self._fail(thread_id, str(exc))

    async def _fail(self, thread_id: uuid.UUID, message: str) -> None:
        await self._stream.publish(thread_id, EVENT_ERROR, {"message": message})
