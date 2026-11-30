"""HTTP and WebSocket surface of the simulator (``docs/DESIGN.md`` §3.5, §3.6).

Each ``/ws`` connection owns one :class:`~flowfield.sim.Simulation` and one bounded
:class:`~flowfield.queue.OutboundQueue`, driven by three cooperating tasks:

- the tick loop, the only task that advances the simulation;
- the sender, the only task that writes to the socket while the session runs;
- the reader, which validates client messages and applies them.

The first task to finish ends the session. The others are cancelled, and the socket is closed
with the code carried by the :class:`_Disconnect` that ended it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from contextlib import suppress

from fastapi import FastAPI, WebSocket, WebSocketDisconnect, status

from flowfield import __version__
from flowfield.config import Settings
from flowfield.protocol import (
    MAX_EDIT_CELLS,
    MAX_MESSAGE_CHARS,
    ClientMessage,
    ControlMsg,
    EditMsg,
    ProtocolError,
    ResetMsg,
    SpeedMsg,
    encode_frame,
    grid_message,
    parse_client_message,
    welcome,
)
from flowfield.queue import OutboundQueue, SlowConsumer
from flowfield.sim import Edit, Params, Simulation

__all__ = ["create_app"]

logger = logging.getLogger(__name__)

DEFAULT_PARAMS = Params(width=64, height=64, seed=0, agents=0)
"""Grid a session starts with: an empty room, paused until the client plays or steps."""

DEFAULT_TPS = 20
"""Ticks per second of a new session."""

MAX_TPS = 60
"""Largest ticks-per-second value a client may request."""

MAX_PROTOCOL_ERRORS = 3
"""Protocol errors tolerated in one session before it is closed."""

MAX_PENDING_CELLS = 65536
"""Cells of edits that may wait for the next tick. Bounds memory while the session is paused."""

_FRAME_QUEUE_CAPACITY = 2
_CONTROL_QUEUE_CAPACITY = 32


class _Disconnect(Exception):
    """Ends a session with a close code.

    Attributes:
        code: WebSocket close code.
        reason: Short close reason, sent to the client.
        final: An optional ``error`` message sent directly before the close, so that it is not
            queued behind data the session has stopped sending.
    """

    def __init__(self, code: int, reason: str, final: dict[str, object] | None = None) -> None:
        super().__init__(reason)
        self.code = code
        self.reason = reason
        self.final = final


class _TokenBucket:
    """Token bucket admitting ``rate`` messages per second, with a burst of up to ``rate``."""

    def __init__(self, rate: int, now: float) -> None:
        self._rate = float(rate)
        self._tokens = float(rate)
        self._last = now

    def take(self, now: float) -> bool:
        """Spend one token at time ``now``, in seconds. Return ``False`` if none is left."""
        self._tokens = min(self._rate, self._tokens + (now - self._last) * self._rate)
        self._last = now
        if self._tokens < 1:
            return False
        self._tokens -= 1
        return True


class _Session:
    """State and tasks of one WebSocket connection.

    Args:
        settings: The server settings that bound this session.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._params = DEFAULT_PARAMS
        self._sim = Simulation(DEFAULT_PARAMS)
        self._queue = OutboundQueue(_FRAME_QUEUE_CAPACITY, _CONTROL_QUEUE_CAPACITY)
        self._playing = False
        self._steps = 0
        self._interval = 1 / DEFAULT_TPS
        self._pending_cells = 0
        self._protocol_errors = 0
        self._wake = asyncio.Event()

    async def run(self, websocket: WebSocket) -> None:
        """Serve the session until the client leaves or a limit closes it.

        Args:
            websocket: The accepted connection.
        """
        self._send_snapshot()
        tasks = {
            asyncio.create_task(self._tick_loop()),
            asyncio.create_task(self._send_loop(websocket)),
            asyncio.create_task(self._read_loop(websocket)),
        }
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        finished = next(iter(done))
        if finished.cancelled() or finished.exception() is None:
            return
        error = finished.exception()
        if isinstance(error, _Disconnect):
            await _close(websocket, error)
        else:
            logger.error("session failed", exc_info=error)
            await _close(websocket, _Disconnect(status.WS_1011_INTERNAL_ERROR, "internal error"))

    def _send_snapshot(self) -> None:
        """Queue the ``welcome``, ``grid`` and a frame describing the current state."""
        self._send_control(welcome(self._sim, self._params, _limits(self._settings)))
        self._send_control(grid_message(self._sim))
        self._queue.offer_frame(encode_frame(self._sim, self._playing))

    def _send_control(self, message: Mapping[str, object]) -> None:
        """Queue a control message, closing the session if the client has fallen behind."""
        try:
            self._queue.offer_control(json.dumps(message, separators=(",", ":")))
        except SlowConsumer as exc:
            raise _Disconnect(status.WS_1013_TRY_AGAIN_LATER, "client is not keeping up") from exc

    async def _tick_loop(self) -> None:
        """Advance the simulation while playing, and once per manual step."""
        while True:
            if self._steps > 0:
                self._steps -= 1
            elif self._playing:
                await asyncio.sleep(self._interval)
                if not self._playing:
                    continue
            else:
                self._wake.clear()
                await self._wake.wait()
                continue
            self._tick_once()

    def _tick_once(self) -> None:
        """Run one tick, then queue its frame and, if the terrain changed, a grid message."""
        field_before = self._sim.field
        self._sim.step()
        self._pending_cells = 0
        self._queue.offer_frame(encode_frame(self._sim, self._playing))
        # The field is recomputed only when an edit changed a wall or an exit, so a new object
        # means the client's copy of the terrain is stale.
        if self._sim.field is not field_before:
            self._send_control(grid_message(self._sim))

    async def _send_loop(self, websocket: WebSocket) -> None:
        """Deliver queued messages, closing the session if one cannot be sent in time."""
        while True:
            message = await self._queue.get()
            try:
                await asyncio.wait_for(
                    _send(websocket, message), timeout=self._settings.send_timeout
                )
            except WebSocketDisconnect:
                return
            except TimeoutError as exc:
                raise _Disconnect(status.WS_1013_TRY_AGAIN_LATER, "client is not reading") from exc

    async def _read_loop(self, websocket: WebSocket) -> None:
        """Receive, validate and apply client messages until the client leaves."""
        loop = asyncio.get_running_loop()
        bucket = _TokenBucket(self._settings.rate_per_second, loop.time())
        while True:
            try:
                message = await asyncio.wait_for(
                    websocket.receive(), timeout=self._settings.idle_timeout
                )
            except TimeoutError as exc:
                raise _Disconnect(status.WS_1001_GOING_AWAY, "session is idle") from exc
            except WebSocketDisconnect:
                return
            if message["type"] == "websocket.disconnect":
                return
            text = message.get("text")
            try:
                if not isinstance(text, str):
                    raise ProtocolError("bad_message", "only text messages are accepted")
                if not bucket.take(loop.time()):
                    raise ProtocolError("rate_limited", "too many messages per second")
                self._apply(parse_client_message(text, self._params.width, self._params.height))
            except ProtocolError as exc:
                self._reject(exc)

    def _reject(self, exc: ProtocolError) -> None:
        """Report a protocol error, closing the session after :data:`MAX_PROTOCOL_ERRORS`."""
        error: dict[str, object] = {"t": "error", "code": exc.code, "detail": exc.detail}
        self._protocol_errors += 1
        if self._protocol_errors >= MAX_PROTOCOL_ERRORS:
            raise _Disconnect(status.WS_1008_POLICY_VIOLATION, "too many protocol errors", error)
        self._send_control(error)

    def _apply(self, msg: ClientMessage) -> None:
        """Act on one validated client message."""
        if isinstance(msg, EditMsg):
            self._queue_edit(msg)
        elif isinstance(msg, ControlMsg):
            self._control(msg)
        elif isinstance(msg, SpeedMsg):
            self._interval = 1 / msg.tps
        else:
            self._reset(msg)

    def _queue_edit(self, msg: EditMsg) -> None:
        """Queue an edit for the next tick, refusing it if too many cells already wait."""
        if self._pending_cells + len(msg.cells) > MAX_PENDING_CELLS:
            raise ProtocolError("rate_limited", "too many edits wait for the next tick")
        self._pending_cells += len(msg.cells)
        self._sim.apply(Edit(kind=msg.kind, cells=msg.cells))

    def _control(self, msg: ControlMsg) -> None:
        """Start or stop playback, or request one manual tick."""
        if msg.action == "play":
            self._playing = True
            self._wake.set()
        elif msg.action == "pause":
            self._playing = False
        else:
            self._steps += 1
            self._wake.set()

    def _reset(self, msg: ResetMsg) -> None:
        """Replace the simulation with a new one and announce its grid."""
        self._params = Params(
            width=msg.width,
            height=msg.height,
            seed=msg.seed,
            agents=msg.agents,
            k_s=msg.ks,
            mu=msg.mu,
        )
        self._sim = Simulation(self._params)
        self._pending_cells = 0
        self._steps = 0
        self._send_snapshot()


async def _send(websocket: WebSocket, message: str | bytes) -> None:
    """Send one queued message as a text or binary WebSocket message."""
    if isinstance(message, bytes):
        await websocket.send_bytes(message)
    else:
        await websocket.send_text(message)


async def _close(websocket: WebSocket, disconnect: _Disconnect) -> None:
    """Send the final error message, if any, and close the socket with the given code.

    Closing is best effort: the client may already be gone.
    """
    with suppress(Exception):
        if disconnect.final is not None:
            await websocket.send_text(json.dumps(disconnect.final, separators=(",", ":")))
        await websocket.close(code=disconnect.code, reason=disconnect.reason)


def _limits(settings: Settings) -> dict[str, int]:
    """Return the limits advertised in ``welcome``."""
    return {
        "message_chars": MAX_MESSAGE_CHARS,
        "edit_cells": MAX_EDIT_CELLS,
        "rate": settings.rate_per_second,
        "idle_seconds": settings.idle_timeout,
        "max_tps": MAX_TPS,
    }


def _origin_allowed(origin: str | None, settings: Settings) -> bool:
    """Return whether a handshake with ``origin`` may proceed."""
    if origin is None:
        return settings.allow_missing_origin
    return origin in settings.allowed_origins


def create_app(settings: Settings) -> FastAPI:
    """Build the ASGI application.

    Args:
        settings: The server configuration. Its limits apply to every session of the app.

    Returns:
        A FastAPI application with ``GET /healthz`` and ``WS /ws``.
    """
    app = FastAPI(
        title="flowfield",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    sessions: set[_Session] = set()

    @app.get("/healthz")
    async def healthz() -> dict[str, object]:
        return {"status": "ok", "sessions": len(sessions)}

    @app.websocket("/ws")
    async def session_socket(websocket: WebSocket) -> None:
        if not _origin_allowed(websocket.headers.get("origin"), settings):
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        # Checking the cap and registering the session happen without an await in between,
        # so concurrent handshakes cannot overshoot it.
        if len(sessions) >= settings.max_sessions:
            await websocket.accept()
            await websocket.close(code=status.WS_1013_TRY_AGAIN_LATER)
            return
        session = _Session(settings)
        sessions.add(session)
        try:
            await websocket.accept()
            await session.run(websocket)
        finally:
            sessions.discard(session)

    return app
