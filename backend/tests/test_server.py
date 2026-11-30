"""WebSocket session behaviour: flow, limits and backpressure (``docs/DESIGN.md`` §3.5, §3.6).

The sessions run through Starlette's :class:`~fastapi.testclient.TestClient`. Frames are
latest-wins, so :func:`_frame_at` skips the superseded ones. Sessions that end normally are closed
through :func:`_session`, which waits for the server to finish them before the test client tears
the application down.
"""

from __future__ import annotations

import asyncio
import base64
import json
import struct
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession

from flowfield import server
from flowfield.config import Settings
from flowfield.protocol import FLAG_PLAYING, FRAME_HEADER_SIZE, MAX_EDIT_CELLS, MAX_MESSAGE_CHARS
from flowfield.server import create_app
from flowfield.sim import Params, Simulation

ORIGIN = "http://127.0.0.1:5173"
HEADERS = {"origin": ORIGIN}
_FRAME = struct.Struct("<2sBBIIII8s")
_MAX_READS = 1000
_SCRIPT = {"t": "reset", "seed": 7, "width": 32, "height": 32, "agents": 150, "mu": 0.1, "ks": 2.0}
_STEPS = 30


@dataclass(frozen=True)
class _Frame:
    """The header of one binary frame."""

    flags: int
    tick: int
    exited: int
    removed: int
    count: int
    digest: bytes


def _settings(**overrides: Any) -> Settings:
    """Settings with a session cap of 2 that accept only :data:`ORIGIN`, plus ``overrides``."""
    options: dict[str, Any] = {"allowed_origins": (ORIGIN,), "max_sessions": 2}
    options.update(overrides)
    return Settings(**options)


def _receive(ws: WebSocketTestSession) -> str | bytes:
    """Return the next text or binary message, raising :class:`WebSocketDisconnect` on close."""
    message = ws.receive()
    if message["type"] == "websocket.close":
        raise WebSocketDisconnect(code=message.get("code", 1000), reason=message.get("reason", ""))
    text = message.get("text")
    return text if text is not None else message["bytes"]


def _text(ws: WebSocketTestSession) -> dict[str, Any]:
    """Return the next message, which must be a JSON text message."""
    raw = _receive(ws)
    assert isinstance(raw, str)
    data = json.loads(raw)
    assert isinstance(data, dict)
    return data


def _frame(ws: WebSocketTestSession) -> _Frame:
    """Return the next message, which must be a well-formed binary frame."""
    raw = _receive(ws)
    assert isinstance(raw, bytes)
    assert len(raw) >= FRAME_HEADER_SIZE
    magic, version, flags, tick, exited, removed, count, digest = _FRAME.unpack_from(raw)
    assert magic == b"FF"
    assert version == 1
    assert len(raw) == FRAME_HEADER_SIZE + 4 * count
    return _Frame(flags, tick, exited, removed, count, digest)


def _frames_until(ws: WebSocketTestSession, predicate: Callable[[_Frame], bool]) -> _Frame:
    """Read frames until one satisfies ``predicate``, and return it."""
    for _ in range(_MAX_READS):
        frame = _frame(ws)
        if predicate(frame):
            return frame
    raise AssertionError("no matching frame arrived")


def _frame_at(ws: WebSocketTestSession, tick: int) -> _Frame:
    """Read frames until the one for ``tick``. Older frames were superseded, so they are skipped."""
    frame = _frames_until(ws, lambda f: f.tick >= tick)
    assert frame.tick == tick, f"expected tick {tick}, got {frame.tick}"
    return frame


def _send(ws: WebSocketTestSession, message: dict[str, Any]) -> None:
    """Send one client message as JSON text."""
    ws.send_text(json.dumps(message, separators=(",", ":")))


def _handshake(ws: WebSocketTestSession) -> tuple[dict[str, Any], dict[str, Any], _Frame]:
    """Read the snapshot a new session starts with: ``welcome``, ``grid`` and a frame."""
    welcome = _text(ws)
    grid = _text(ws)
    frame = _frame(ws)
    return welcome, grid, frame


def _reset(
    ws: WebSocketTestSession, message: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Send ``reset`` and return the ``welcome`` and ``grid`` of the new simulation.

    A frame of the previous simulation may still be queued (a known limitation of latest-wins
    delivery). It can only arrive before ``welcome``, so it is skipped.
    """
    _send(ws, message)
    while True:
        raw = _receive(ws)
        if isinstance(raw, str):
            data = json.loads(raw)
            if data["t"] == "welcome":
                return data, _text(ws)


def _run_script(ws: WebSocketTestSession) -> list[bytes]:
    """Reset to :data:`_SCRIPT`, step :data:`_STEPS` times in lockstep, return each digest."""
    _reset(ws, _SCRIPT)
    digests = []
    for tick in range(1, _STEPS + 1):
        _send(ws, {"t": "control", "action": "step"})
        digests.append(_frame_at(ws, tick).digest)
    return digests


def _reference_digests() -> list[bytes]:
    """Digest after each of :data:`_STEPS` steps of the script, computed in-process."""
    sim = Simulation(Params(width=32, height=32, seed=7, agents=150, k_s=2.0, mu=0.1))
    digests = []
    for _ in range(_STEPS):
        sim.step()
        digests.append(sim.digest())
    return digests


def _session_count(client: TestClient) -> int:
    """Return the number of open sessions reported by ``/healthz``."""
    count = client.get("/healthz").json()["sessions"]
    assert isinstance(count, int)
    return count


@contextmanager
def _session(
    client: TestClient, headers: dict[str, str] = HEADERS
) -> Iterator[WebSocketTestSession]:
    """Open a ``/ws`` session that the test ends by closing it.

    On exit the client disconnects and then waits until ``/healthz`` no longer counts the session.
    Without this wait, the test client can cancel the application before it has processed the
    disconnect, which would surface as a spurious ``CancelledError`` at teardown.
    """
    before = _session_count(client)
    with client.websocket_connect("/ws", headers=headers) as ws:
        try:
            yield ws
        finally:
            ws.close()
            for _ in range(_MAX_READS):
                if _session_count(client) == before:
                    break
            else:
                raise AssertionError("session was not released after the client disconnected")


def _grid_cells(grid: dict[str, Any]) -> bytes:
    """Return the decoded row-major cell bytes of a ``grid`` message."""
    return base64.b64decode(grid["cells"], validate=True)


def _grid_field(grid: dict[str, Any]) -> tuple[int, ...]:
    """Return the decoded floor field of a ``grid`` message, as ``u16`` values."""
    raw = base64.b64decode(grid["field"], validate=True)
    return struct.unpack(f"<{len(raw) // 2}H", raw)


def test_new_session_sends_welcome_grid_and_initial_frame() -> None:
    with TestClient(create_app(_settings())) as client, _session(client) as ws:
        welcome, grid, frame = _handshake(ws)

    assert welcome == {
        "t": "welcome",
        "v": 1,
        "width": 64,
        "height": 64,
        "seed": 0,
        "tick": 0,
        "limits": {
            "message_chars": MAX_MESSAGE_CHARS,
            "edit_cells": MAX_EDIT_CELLS,
            "rate": 60,
            "idle_seconds": 600,
            "max_tps": 60,
        },
    }
    assert (grid["t"], grid["width"], grid["height"]) == ("grid", 64, 64)
    assert len(_grid_cells(grid)) == 64 * 64
    # An empty room without exits: every cell is unreachable.
    assert _grid_field(grid) == (0xFFFF,) * (64 * 64)
    assert (frame.flags, frame.tick, frame.count) == (0, 0, 0)
    assert frame.digest == Simulation(Params(width=64, height=64, seed=0, agents=0)).digest()


def test_wall_edit_is_reflected_in_the_next_grid() -> None:
    cells = [[3, 4], [5, 6]]
    with TestClient(create_app(_settings())) as client, _session(client) as ws:
        _handshake(ws)
        _send(ws, {"t": "edit", "kind": "wall", "cells": cells})
        _send(ws, {"t": "control", "action": "step"})
        grid = _text(ws)
        assert grid["t"] == "grid"
        terrain = _grid_cells(grid)
        for x, y in cells:
            assert terrain[y * 64 + x] == 1
        assert terrain.count(1) == len(cells)
        assert _frame_at(ws, 1).tick == 1


def test_play_advances_ticks_and_pause_stops_them() -> None:
    with TestClient(create_app(_settings())) as client, _session(client) as ws:
        _handshake(ws)
        _send(ws, {"t": "speed", "tps": 60})
        _send(ws, {"t": "control", "action": "play"})
        playing = _frames_until(ws, lambda f: bool(f.flags & FLAG_PLAYING) and f.tick >= 3)
        assert playing.tick >= 3

        # Pausing produces no frame on its own; the step that follows is the first one after it.
        _send(ws, {"t": "control", "action": "pause"})
        _send(ws, {"t": "control", "action": "step"})
        tick = _frames_until(ws, lambda f: not f.flags & FLAG_PLAYING).tick
        assert tick > playing.tick
        for _ in range(3):
            _send(ws, {"t": "control", "action": "step"})
            frame = _frame_at(ws, tick + 1)
            assert frame.flags == 0
            tick = frame.tick


def test_reset_twice_with_same_seed_gives_identical_digests_per_step() -> None:
    # Two scripts send about 60 messages back to back; the rate limit is not under test here.
    settings = _settings(rate_per_second=10000)
    with TestClient(create_app(settings)) as client, _session(client) as ws:
        _handshake(ws)
        first = _run_script(ws)
        second = _run_script(ws)

    assert first == second
    assert first == _reference_digests()
    assert len(set(first)) > 1


def test_reset_announces_the_new_grid_and_seed() -> None:
    with TestClient(create_app(_settings())) as client, _session(client) as ws:
        _handshake(ws)
        welcome, grid = _reset(ws, {**_SCRIPT, "width": 16, "height": 20, "agents": 0})
    assert (welcome["width"], welcome["height"], welcome["seed"]) == (16, 20, 7)
    assert (grid["width"], grid["height"]) == (16, 20)
    assert len(_grid_cells(grid)) == 16 * 20


@pytest.mark.parametrize("raw", ["not json", "[]", '{"t":"speed","tps":0}'])
def test_invalid_message_gets_bad_message_error_and_session_survives(raw: str) -> None:
    with TestClient(create_app(_settings())) as client, _session(client) as ws:
        _handshake(ws)
        ws.send_text(raw)
        error = _text(ws)
        assert error["t"] == "error"
        assert error["code"] == "bad_message"
        _send(ws, {"t": "control", "action": "step"})
        assert _frame_at(ws, 1).tick == 1


@pytest.mark.parametrize(
    ("message", "code"),
    [
        ({"t": "edit", "kind": "wall", "cells": [[64, 0]]}, "bad_message"),
        ({"t": "edit", "kind": "paint", "cells": []}, "bad_message"),
        ({"t": "control", "action": "play", "extra": 1}, "bad_message"),
        ({"t": "edit", "kind": "wall", "cells": [[0, 0]] * (MAX_EDIT_CELLS + 1)}, "too_large"),
    ],
)
def test_schema_violations_are_reported_with_their_code(message: dict[str, Any], code: str) -> None:
    with TestClient(create_app(_settings())) as client, _session(client) as ws:
        _handshake(ws)
        _send(ws, message)
        error = _text(ws)
    assert (error["t"], error["code"]) == ("error", code)


def test_third_protocol_error_closes_the_session_with_1008() -> None:
    with (
        TestClient(create_app(_settings())) as client,
        client.websocket_connect("/ws", headers=HEADERS) as ws,
    ):
        _handshake(ws)
        ws.send_text("not json")
        assert _text(ws)["code"] == "bad_message"
        ws.send_text("[]")
        assert _text(ws)["code"] == "bad_message"
        ws.send_text('{"t":"speed","tps":0}')
        final = _text(ws)
        assert (final["t"], final["code"]) == ("error", "bad_message")
        with pytest.raises(WebSocketDisconnect) as info:
            _receive(ws)
    assert info.value.code == 1008


def test_message_above_64_kib_is_rejected_and_exact_limit_is_accepted() -> None:
    step = json.dumps({"t": "control", "action": "step"}, separators=(",", ":"))
    with TestClient(create_app(_settings())) as client, _session(client) as ws:
        _handshake(ws)
        ws.send_text("{" + " " * MAX_MESSAGE_CHARS)
        error = _text(ws)
        assert (error["t"], error["code"]) == ("error", "too_large")

        # Trailing whitespace keeps the JSON valid while the message reaches the exact limit.
        ws.send_text(step.ljust(MAX_MESSAGE_CHARS))
        assert _frame_at(ws, 1).tick == 1


@pytest.mark.parametrize("origin", ["https://example.invalid", "http://127.0.0.1:5174", "null"])
def test_forbidden_origin_is_refused_before_accept(origin: str) -> None:
    with (
        TestClient(create_app(_settings())) as client,
        pytest.raises(WebSocketDisconnect) as info,
        client.websocket_connect("/ws", headers={"origin": origin}),
    ):
        pass
    assert info.value.code == 1008


def test_missing_origin_is_refused_by_default() -> None:
    with (
        TestClient(create_app(_settings())) as client,
        pytest.raises(WebSocketDisconnect) as info,
        client.websocket_connect("/ws"),
    ):
        pass
    assert info.value.code == 1008


def test_missing_origin_is_accepted_when_explicitly_allowed() -> None:
    settings = _settings(allow_missing_origin=True)
    with TestClient(create_app(settings)) as client, _session(client, headers={}) as ws:
        welcome, _, _ = _handshake(ws)
    assert welcome["t"] == "welcome"


def test_session_beyond_the_cap_is_closed_with_1013() -> None:
    with TestClient(create_app(_settings(max_sessions=2))) as client, ExitStack() as stack:
        for _ in range(2):
            _handshake(stack.enter_context(_session(client)))
        extra = stack.enter_context(client.websocket_connect("/ws", headers=HEADERS))
        with pytest.raises(WebSocketDisconnect) as info:
            _receive(extra)
        assert info.value.code == 1013
        assert client.get("/healthz").json() == {"status": "ok", "sessions": 2}


def test_healthz_counts_open_sessions_and_releases_them_on_close() -> None:
    with TestClient(create_app(_settings())) as client:
        assert client.get("/healthz").json()["sessions"] == 0
        with _session(client) as first:
            _handshake(first)
            assert client.get("/healthz").json()["sessions"] == 1
            with _session(client) as second:
                _handshake(second)
                assert client.get("/healthz").json()["sessions"] == 2
        assert client.get("/healthz").json()["sessions"] == 0


def test_refused_origin_does_not_occupy_a_session_slot() -> None:
    with TestClient(create_app(_settings(max_sessions=1))) as client:
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect("/ws", headers={"origin": "https://example.invalid"}),
        ):
            pass
        with _session(client) as ws:
            assert _handshake(ws)[0]["t"] == "welcome"


def test_rate_limit_rejects_bursts_and_recovers_after_refill() -> None:
    with (
        TestClient(create_app(_settings(rate_per_second=2))) as client,
        _session(client) as ws,
    ):
        _handshake(ws)
        # A bucket of 2 tokens admits the first two messages; the third is refused.
        _send(ws, {"t": "control", "action": "pause"})
        _send(ws, {"t": "control", "action": "pause"})
        _send(ws, {"t": "control", "action": "pause"})
        error = _text(ws)
        assert (error["t"], error["code"]) == ("error", "rate_limited")

        # One token is refilled every half second at 2 messages per second.
        time.sleep(0.6)
        _send(ws, {"t": "control", "action": "step"})
        assert _frame_at(ws, 1).tick == 1


def test_idle_session_is_closed_with_1001() -> None:
    with (
        TestClient(create_app(_settings(idle_timeout=1))) as client,
        client.websocket_connect("/ws", headers=HEADERS) as ws,
    ):
        _handshake(ws)
        with pytest.raises(WebSocketDisconnect) as info:
            _receive(ws)
    assert info.value.code == 1001


def test_client_that_never_reads_is_closed_with_1013(monkeypatch: pytest.MonkeyPatch) -> None:
    async def stalled_send(_websocket: object, _message: str | bytes) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(server, "_send", stalled_send)
    with (
        TestClient(create_app(_settings(send_timeout=0.05))) as client,
        client.websocket_connect("/ws", headers=HEADERS) as ws,
        pytest.raises(WebSocketDisconnect) as info,
    ):
        _receive(ws)
    assert info.value.code == 1013
