# /tests/unit/services/test_chat_runner.py
"""ChatRunner: the background half of the gateway, and the ways it must not leak.

The run lives in the API process now, not in the request. That buys the property the
gateway exists for — a disconnect loses nothing — and takes on the one it must prove:
a task nobody is waiting for is still a task somebody has to own. Every test below is
about ownership: the registry empties, a crash still ends the thread, and shutdown
leaves nothing pending.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest

from rag.schemas import StatusEvent, StatusStage, TokenEvent
from services.chat_events import ChatEvent, DoneEvent
from services.chat_runner import ChatRunner


class FakeStream:
    """Records published events. `is_terminal` mirrors ChatStream's vocabulary."""

    def __init__(self) -> None:
        self.published: list[tuple[uuid.UUID, str, dict]] = []

    async def publish(self, thread_id: uuid.UUID, event: str, data: dict) -> str:
        self.published.append((thread_id, event, data))
        return f"1-{len(self.published)}"

    def events_for(self, thread_id: uuid.UUID) -> list[str]:
        return [event for tid, event, _ in self.published if tid == thread_id]


@pytest.fixture
def stream() -> FakeStream:
    return FakeStream()


@pytest.fixture
async def runner(stream: FakeStream) -> AsyncIterator[ChatRunner]:
    chat_runner = ChatRunner(stream)
    yield chat_runner
    await chat_runner.shutdown()


def done(*, stopped: bool = False) -> DoneEvent:
    return DoneEvent(
        session_id=uuid.uuid4(),
        answer_id=uuid.uuid4(),
        generation_time_ms=0,
        model_name=None,
        chunks_used_count=0,
        stopped=stopped,
    )


async def an_answer(stop) -> AsyncIterator[ChatEvent]:
    yield StatusEvent(stage=StatusStage.GENERATING)
    yield TokenEvent(text="hello")
    yield done()


@pytest.mark.asyncio
async def test_the_producers_events_reach_the_stream_in_order(
    runner: ChatRunner, stream: FakeStream
) -> None:
    thread_id = uuid.uuid4()

    await runner.start(thread_id, an_answer)
    await runner.wait_for(thread_id)

    assert stream.events_for(thread_id) == ["status", "token", "done"]


@pytest.mark.asyncio
async def test_a_finished_run_is_no_longer_held(runner: ChatRunner) -> None:
    """The registry is the leak: a set that only ever grows is the bug this guards."""
    thread_id = uuid.uuid4()

    await runner.start(thread_id, an_answer)
    await runner.wait_for(thread_id)

    assert runner.active == 0


@pytest.mark.asyncio
async def test_a_crashing_producer_still_ends_the_thread(
    runner: ChatRunner, stream: FakeStream
) -> None:
    """A client parked on the stream must never wait forever for an answer that died."""

    async def explodes(stop) -> AsyncIterator[ChatEvent]:
        yield TokenEvent(text="half an ans")
        raise RuntimeError("the model hung up")

    thread_id = uuid.uuid4()
    await runner.start(thread_id, explodes)
    await runner.wait_for(thread_id)

    assert stream.events_for(thread_id) == ["token", "error"]
    assert runner.active == 0


@pytest.mark.asyncio
async def test_a_producer_that_just_stops_is_reported_as_an_error(
    runner: ChatRunner, stream: FakeStream
) -> None:
    """Ending without `done` is a bug in the producer, not a silently fine outcome."""

    async def forgets_to_finish(stop) -> AsyncIterator[ChatEvent]:
        yield TokenEvent(text="...")

    thread_id = uuid.uuid4()
    await runner.start(thread_id, forgets_to_finish)
    await runner.wait_for(thread_id)

    assert stream.events_for(thread_id) == ["token", "error"]


@pytest.mark.asyncio
async def test_shutdown_cancels_a_run_in_flight_and_waits_for_it(
    runner: ChatRunner, stream: FakeStream
) -> None:
    """The other leak: a task still pending when the process goes down."""
    started = asyncio.Event()

    async def never_finishes(stop) -> AsyncIterator[ChatEvent]:
        yield TokenEvent(text="first")
        started.set()
        await asyncio.sleep(3600)
        yield done()

    thread_id = uuid.uuid4()
    await runner.start(thread_id, never_finishes)
    await started.wait()
    assert runner.active == 1

    await runner.shutdown()

    assert runner.active == 0
    # A cancelled run still gets a terminal event, so a client reconnecting after a
    # deploy is told the answer is gone rather than hanging on a dead thread.
    assert stream.events_for(thread_id)[-1] == "error"


@pytest.mark.asyncio
async def test_a_disconnect_does_not_reach_the_run(
    runner: ChatRunner, stream: FakeStream
) -> None:
    """The point of the whole design: nothing about reading affects the running.

    There is no reader here at all — the run is started and never watched — and it
    still completes and writes every event.
    """
    thread_id = uuid.uuid4()

    await runner.start(thread_id, an_answer)
    await runner.wait_for(thread_id)

    assert stream.events_for(thread_id)[-1] == "done"


@pytest.mark.asyncio
async def test_starting_the_same_thread_twice_is_refused(runner: ChatRunner) -> None:
    """Two runs on one thread would interleave their tokens into one unreadable answer."""
    thread_id = uuid.uuid4()

    async def slow(stop) -> AsyncIterator[ChatEvent]:
        await asyncio.sleep(3600)
        yield done()

    await runner.start(thread_id, slow)

    with pytest.raises(ValueError):
        await runner.start(thread_id, slow)


@pytest.mark.asyncio
async def test_shutdown_is_safe_with_nothing_running(runner: ChatRunner) -> None:
    await runner.shutdown()

    assert runner.active == 0


@pytest.mark.asyncio
async def test_drain_lets_a_nearly_finished_run_land(
    runner: ChatRunner, stream: FakeStream
) -> None:
    """A deploy should not kill an answer that was one token from done."""

    async def almost_done(stop) -> AsyncIterator[ChatEvent]:
        yield TokenEvent(text="last")
        await asyncio.sleep(0.05)
        yield done()

    thread_id = uuid.uuid4()
    await runner.start(thread_id, almost_done)

    await runner.drain(timeout=5)

    assert stream.events_for(thread_id) == ["token", "done"]
    assert runner.active == 0


@pytest.mark.asyncio
async def test_drain_gives_up_on_a_run_that_will_not_end(
    runner: ChatRunner, stream: FakeStream
) -> None:
    """The grace period is bounded: a hung run must not hold the process open."""

    async def never_ends(stop) -> AsyncIterator[ChatEvent]:
        yield TokenEvent(text="...")
        await asyncio.sleep(3600)

    thread_id = uuid.uuid4()
    await runner.start(thread_id, never_ends)

    await runner.drain(timeout=0.05)

    assert runner.active == 0
    assert stream.events_for(thread_id)[-1] == "error"


@pytest.mark.asyncio
async def test_a_stop_request_reaches_the_producer(
    runner: ChatRunner, stream: FakeStream
) -> None:
    """Cooperative, not `task.cancel()`: the producer has to be able to finish tidily.

    A cancelled task cannot yield again, and stopping is precisely the case where the
    run still has work to do — persist what was said, then say `done`.
    """
    seen_stop = asyncio.Event()

    async def watches_the_signal(stop) -> AsyncIterator[ChatEvent]:
        yield TokenEvent(text="one")
        while not stop.requested:
            await asyncio.sleep(0.01)
        seen_stop.set()
        yield done(stopped=True)

    thread_id = uuid.uuid4()
    await runner.start(thread_id, watches_the_signal)

    await runner.request_stop(thread_id)
    await runner.wait_for(thread_id)

    assert seen_stop.is_set()
    assert stream.events_for(thread_id) == ["token", "done"]
    assert runner.active == 0


@pytest.mark.asyncio
async def test_a_producer_that_ignores_the_stop_is_cancelled(
    runner: ChatRunner, stream: FakeStream
) -> None:
    """The fallback: Stop has to stop, even a producer parked on a slow provider call."""

    async def ignores_it(stop) -> AsyncIterator[ChatEvent]:
        yield TokenEvent(text="one")
        await asyncio.sleep(3600)

    thread_id = uuid.uuid4()
    await runner.start(thread_id, ignores_it)

    await runner.request_stop(thread_id, grace=0.05)

    assert runner.active == 0
    assert stream.events_for(thread_id)[-1] == "error"


@pytest.mark.asyncio
async def test_stopping_a_thread_that_is_not_running_is_harmless(
    runner: ChatRunner,
) -> None:
    """Stop is idempotent: a second click, or one after the answer landed, is a no-op."""
    await runner.request_stop(uuid.uuid4())

    assert runner.active == 0
