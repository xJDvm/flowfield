"""Bounded outbound queue for one WebSocket session.

Frames are full simulation snapshots, so a slow consumer only ever needs the newest one. Frames
are therefore allowed to go stale: when the frame slot is full the oldest pending frame is
discarded and counted in :attr:`OutboundQueue.dropped`. Control messages are never dropped
silently; once ``control_capacity`` of them are pending, :meth:`OutboundQueue.offer_control`
raises :class:`SlowConsumer` so the caller can disconnect the client.

The queue is single-consumer and must be used from one event loop.
"""

from __future__ import annotations

import asyncio
from collections import deque

__all__ = ["OutboundQueue", "SlowConsumer"]


class SlowConsumer(Exception):
    """Raised when a client has too many pending control messages to keep up with them."""


class OutboundQueue:
    """Outbound message queue with latest-frame-wins frames and bounded control messages.

    Args:
        frame_capacity: Maximum number of pending frames before the oldest is dropped. Must be
            at least 1.
        control_capacity: Maximum number of pending control messages. Must be at least 1.

    Raises:
        ValueError: If either capacity is smaller than 1.

    Attributes:
        dropped: Number of frames discarded without being delivered, either because a newer
            frame replaced them while the queue was full or because :meth:`get` superseded them.
    """

    def __init__(self, frame_capacity: int = 2, control_capacity: int = 32) -> None:
        if frame_capacity < 1:
            raise ValueError(f"frame_capacity must be at least 1, got {frame_capacity}")
        if control_capacity < 1:
            raise ValueError(f"control_capacity must be at least 1, got {control_capacity}")
        self._frame_capacity = frame_capacity
        self._control_capacity = control_capacity
        self._frames: deque[bytes] = deque()
        self._controls: deque[str] = deque()
        self._ready = asyncio.Event()
        self.dropped = 0

    def offer_frame(self, data: bytes) -> bool:
        """Queue a frame, discarding the oldest pending frame if the queue is full.

        Args:
            data: Encoded frame to deliver.

        Returns:
            ``True`` if the frame was queued without dropping anything, ``False`` if an older
            pending frame was dropped to make room.
        """
        replaced_older = len(self._frames) >= self._frame_capacity
        if replaced_older:
            self._frames.popleft()
            self.dropped += 1
        self._frames.append(data)
        self._ready.set()
        return not replaced_older

    def offer_control(self, msg: str) -> None:
        """Queue a control message, which is always delivered before any frame.

        Args:
            msg: Serialised control message.

        Raises:
            SlowConsumer: If ``control_capacity`` control messages are already pending.
        """
        if len(self._controls) >= self._control_capacity:
            raise SlowConsumer(
                f"{self._control_capacity} control messages pending; client is not keeping up"
            )
        self._controls.append(msg)
        self._ready.set()

    async def get(self) -> str | bytes:
        """Wait for and return the next message to send.

        Pending control messages are returned first, in FIFO order. Otherwise the newest pending
        frame is returned and every older pending frame is discarded, since it is superseded and
        must not be sent after a newer snapshot.

        Returns:
            A control message as ``str``, or an encoded frame as ``bytes``.
        """
        while not self._controls and not self._frames:
            self._ready.clear()
            await self._ready.wait()
        if self._controls:
            return self._controls.popleft()
        newest = self._frames.pop()
        self.dropped += len(self._frames)
        self._frames.clear()
        return newest
