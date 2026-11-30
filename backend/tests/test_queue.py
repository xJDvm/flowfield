"""Tests for the bounded outbound queue, driven through ``asyncio.run`` without plugins."""

from __future__ import annotations

import asyncio

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from flowfield.queue import OutboundQueue, SlowConsumer

_GUARD_SECONDS = 1.0


async def _get_guarded(queue: OutboundQueue) -> str | bytes:
    """Await ``queue.get()`` with a timeout so a missing wake-up fails instead of hanging."""
    return await asyncio.wait_for(queue.get(), timeout=_GUARD_SECONDS)


def test_defaults_match_design() -> None:
    queue = OutboundQueue()
    assert queue.dropped == 0
    for i in range(32):
        queue.offer_control(f"c{i}")
    with pytest.raises(SlowConsumer):
        queue.offer_control("c32")


@pytest.mark.parametrize(("frame_capacity", "control_capacity"), [(0, 32), (-1, 32), (2, 0)])
def test_rejects_capacities_below_one(frame_capacity: int, control_capacity: int) -> None:
    with pytest.raises(ValueError, match="at least 1"):
        OutboundQueue(frame_capacity=frame_capacity, control_capacity=control_capacity)


def test_stalled_consumer_drops_stale_frames_and_counts_them() -> None:
    async def scenario() -> tuple[list[bool], int, str | bytes, int]:
        queue = OutboundQueue(frame_capacity=2)
        results = [queue.offer_frame(f"f{i}".encode()) for i in range(5)]
        dropped_while_stalled = queue.dropped
        newest = await _get_guarded(queue)
        return results, dropped_while_stalled, newest, queue.dropped

    results, dropped_while_stalled, newest, dropped_after_get = asyncio.run(scenario())

    # Frames 0..2 fit or replace an older one; each offer after the first two drops one.
    assert results == [True, True, False, False, False]
    assert dropped_while_stalled == 3
    assert newest == b"f4"
    # Frame 3 was superseded by the newest frame when it was taken.
    assert dropped_after_get == 4


def test_get_returns_newest_frame_and_never_replays_stale_ones() -> None:
    async def scenario() -> list[str | bytes]:
        queue = OutboundQueue(frame_capacity=2)
        queue.offer_frame(b"a")
        queue.offer_frame(b"b")
        first = await _get_guarded(queue)
        queue.offer_frame(b"c")
        second = await _get_guarded(queue)
        return [first, second]

    assert asyncio.run(scenario()) == [b"b", b"c"]


def test_controls_are_kept_in_fifo_order_and_precede_frames() -> None:
    messages = [f"ctl-{i}" for i in range(32)]

    async def scenario() -> list[str | bytes]:
        queue = OutboundQueue()
        queue.offer_frame(b"frame-1")
        for msg in messages:
            queue.offer_control(msg)
        queue.offer_frame(b"frame-2")
        return [await _get_guarded(queue) for _ in range(33)]

    received = asyncio.run(scenario())

    assert received[:32] == messages
    assert received[32] == b"frame-2"


def test_thirty_third_control_raises_slow_consumer_and_keeps_earlier_ones() -> None:
    async def scenario() -> list[str | bytes]:
        queue = OutboundQueue(control_capacity=32)
        for i in range(32):
            queue.offer_control(f"ctl-{i}")
        with pytest.raises(SlowConsumer):
            queue.offer_control("ctl-32")
        return [await _get_guarded(queue) for _ in range(32)]

    assert asyncio.run(scenario()) == [f"ctl-{i}" for i in range(32)]


def test_rejected_control_does_not_consume_a_slot() -> None:
    async def scenario() -> list[str | bytes]:
        queue = OutboundQueue(control_capacity=1)
        queue.offer_control("first")
        with pytest.raises(SlowConsumer):
            queue.offer_control("second")
        taken = await _get_guarded(queue)
        queue.offer_control("third")
        return [taken, await _get_guarded(queue)]

    assert asyncio.run(scenario()) == ["first", "third"]


def test_get_wakes_when_a_control_message_arrives() -> None:
    async def scenario() -> str | bytes:
        queue = OutboundQueue()
        waiter = asyncio.create_task(queue.get())
        await asyncio.sleep(0)
        assert not waiter.done()
        queue.offer_control("welcome")
        return await asyncio.wait_for(waiter, timeout=_GUARD_SECONDS)

    assert asyncio.run(scenario()) == "welcome"


def test_get_wakes_when_a_frame_arrives() -> None:
    async def scenario() -> str | bytes:
        queue = OutboundQueue()
        waiter = asyncio.create_task(queue.get())
        await asyncio.sleep(0)
        assert not waiter.done()
        queue.offer_frame(b"snapshot")
        return await asyncio.wait_for(waiter, timeout=_GUARD_SECONDS)

    assert asyncio.run(scenario()) == b"snapshot"


def test_get_waits_again_after_draining_a_wakeup() -> None:
    async def scenario() -> str | bytes:
        queue = OutboundQueue()
        queue.offer_control("only")
        assert await _get_guarded(queue) == "only"
        waiter = asyncio.create_task(queue.get())
        await asyncio.sleep(0)
        assert not waiter.done()
        queue.offer_frame(b"later")
        return await asyncio.wait_for(waiter, timeout=_GUARD_SECONDS)

    assert asyncio.run(scenario()) == b"later"


@settings(deadline=None, max_examples=200)
@given(
    frame_count=st.integers(min_value=1, max_value=100),
    frame_capacity=st.integers(min_value=1, max_value=10),
)
def test_single_get_accounts_for_every_frame(frame_count: int, frame_capacity: int) -> None:
    async def scenario() -> tuple[str | bytes, int]:
        queue = OutboundQueue(frame_capacity=frame_capacity)
        for i in range(frame_count):
            queue.offer_frame(i.to_bytes(4, "little"))
        newest = await _get_guarded(queue)
        return newest, queue.dropped

    newest, dropped = asyncio.run(scenario())

    assert newest == (frame_count - 1).to_bytes(4, "little")
    assert dropped == frame_count - 1


_OPS = st.lists(st.sampled_from(["frame", "control", "get"]), max_size=150)


@settings(deadline=None, max_examples=200)
@given(
    ops=_OPS,
    frame_capacity=st.integers(min_value=1, max_value=4),
    control_capacity=st.integers(min_value=1, max_value=6),
)
def test_random_operations_match_reference_model(
    ops: list[str], frame_capacity: int, control_capacity: int
) -> None:
    async def scenario() -> None:
        queue = OutboundQueue(frame_capacity=frame_capacity, control_capacity=control_capacity)
        frames: list[bytes] = []
        controls: list[str] = []
        dropped = 0
        for i, op in enumerate(ops):
            if op == "frame":
                data = i.to_bytes(4, "little")
                accepted_without_drop = len(frames) < frame_capacity
                if not accepted_without_drop:
                    frames.pop(0)
                    dropped += 1
                frames.append(data)
                assert queue.offer_frame(data) is accepted_without_drop
            elif op == "control":
                msg = f"c{i}"
                if len(controls) >= control_capacity:
                    with pytest.raises(SlowConsumer):
                        queue.offer_control(msg)
                else:
                    controls.append(msg)
                    queue.offer_control(msg)
            elif controls or frames:
                got = await _get_guarded(queue)
                if controls:
                    assert got == controls.pop(0)
                else:
                    assert got == frames[-1]
                    dropped += len(frames) - 1
                    frames.clear()
            assert queue.dropped == dropped

    asyncio.run(scenario())
